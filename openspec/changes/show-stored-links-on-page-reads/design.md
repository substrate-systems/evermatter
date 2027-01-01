# Design

The spec deltas state what each reader does. This file says how, why and in which order, and it names requirements by title. "A page read lists the stored links of its page" defines the term "stored link". Line numbers are those of the commit that this change starts from.

## Context

In store mode, `observe_memory` keeps links of a unit as rows of `store_relationships`, and the page's text does not hold those links. `make-vault-store-canonical` decided this (its design decision D10), and this change does not reopen it.

Today these readers behave as follows:

- An exact unit read lists the first ten outgoing links of the unit (`_unasked_stored_relationships`). It lists no incoming link.
- A page read calls no reader of these rows, except for the replacement pairs within the page that its unit list uses (`current_supersessions`).
- The inbound read measures wikilinks and derived mentions. For a page that only stored links reach, it answers with an empty `inbound` and a `count` of 0.
- `suggest_links` leaves out only the pages that the note's wikilinks name.
- The reply to a delete counts written links in `inbound_link_count`. For a page that only stored links reach, a person reads 0.
- Graph context drops every stored link. The derived edge exists, but it lacks three stamps that `graph_context` requires of a unit's edge (D7).
- For a restricted caller, every reader of the graph can lose the stored links of a page that also writes links (D7).

## Goals and non-goals

**Goals:** the outcomes of the requirements in the three spec deltas.

**Non-goals.** These keep their present behaviour:

- the audits of pages without links, `ingested_into`, `cited_by` and `pictures`;
- the `neighborhood` and `provenance` of a context pack. They hold wikilinks only, as "One-Hop Wikilink Neighbourhood Ranked By Co-Citation" says;
- the preview of a move, because stored links follow the page (`move_page`);
- a delete that a fold or a curation step makes. The audit names each lost end;
- the graph's treatment of a replaced Source: it drops a stored link there, as it drops an authored one;
- a copy that a store marks as superseded. No product write makes one;
- the exact unit read lists outgoing links only;
- `read_guarded_note`, a service command that reads one note to guard a write;
- the vocabulary: the change adds no relation type and branches on none.

## How each reader judges a stored link

One rule holds for every reader. A link shows exactly when both of its ends stand, are current and are visible to the caller. When one of them is not, no reply differs in any other way. The table gives the state after this change.

| Reader | How it judges each end | A removed line | A replaced file | A withheld end |
|---|---|---|---|---|
| Page read in each form, inbound read, delete reply, link suggestions | `page_links` judges both ends (D1) | No link | The link counts for the page that answers (D11) | No link and no trace |
| Exact unit read | The unit that was asked for must stand. `_visible_relationships` judges the other end | No link to a removed unit | As in the page read (D11) | No link and no trace |
| Unit list of a page | Both units must stand on the page (`same_page_supersessions`) | No pair | Does not arise, as both ends are on one page | A restricted caller gets no list |
| Graph context, brief, search by a relation, recall connections, map | `GraphView.edge` and `_edge_recall_allowed` judge both ends. A page that has a line of the link must be released in full (D7), also before the link counts toward a bound on rows | No edge | No edge, as for an authored link | No edge and no trace (D7) |
| Audit of lost ends (`_check_relationship_orphans`) | It names each end that no longer stands | Named, with the way to repair it | Not named | Its stored part is served to the owner only |
| Relations block of a page's file on disk | It is the owner's own file and no reply | Kept, as the store keeps the link | Kept | Does not arise |
| The other readers in the non-goals | They read no stored link | – | – | – |

## Decisions

### D1. One function reads the rows when the page is read

`unit_edges.page_links` stands beside `relationship_page`. It reads both directions of one page, with the other pages whose links that page counts (D11). For each direction it returns the visible items, the exact total, the next cursor and the set of linked pages. The page read, the inbound read, the delete and `suggest_links` call it.

- It uses the frame of `relationship_page`: the read budget, the release decision context, the request snapshot and the parser check.
- Outgoing rows come from `identities_at` and `outgoing_unit_batch`. The first is asked for the anchors that stand on the page now, as `_relationship_edge_batches` asks it for the graph. `units_on` does not serve here, because it also gives units that were removed.
- `relationships.incoming_at` gives the incoming rows of one or more paths. It seeks `store_relationships_by_target_unit` and `store_relationships_by_target_page`, and gives the rows as they come. Each index holds the item order of "Each direction gives an exact total and its first ten links" for one unit or one page only. An order across several would need a temporary sort of all their rows. The exact total reads every row in any case, so `page_links` counts them in the order of the index and keeps the first items of the reply while it counts. It never holds more than one item above the limit.
- `_visible_relationships` judged the target end only. A parameter now names the end to judge, so that incoming rows are judged at their source end. The end on the page that is read is judged there too. `_RelationshipEndpoint.from_units` gives the anchors that name exactly one unit, for either end.

A stored link outlives its line: "Removing a unit keeps its stored relationships" in `make-vault-store-canonical` promises that. A line keeps its links as long as its anchor stands, whatever its words. `require_kept` already refuses an edit that drops a linked anchor, unless the edit retires that unit by name. A link can therefore lose its line through such an edit, an edit outside Evermatter or a delete.

The links come from the rows, but the check of an end reads the parser's row of that page, as the unit read does (`_current_parent`). When that row lags behind the page, the direction is unchecked. It is unchecked too when a line on a page without an id takes the name of a line that was moved away. The address of that name still leads to the moved line, so nothing tells how to name the new one.

Alternatives that lost:

- **Read the derived graph.** Its edges follow the store with a delay, so a link would be missing just after its save.
- **Write the links into the page's text.** This reverses D10 of `make-vault-store-canonical`, and links saved earlier would need an edit.
- **Derive the links into the inbound index.** This needs a new store version. The previews of a move would also receive links that have no text to rewrite.
- **Call `relationship_page` for each unit.** The number of reads grows with the page, and incoming links stay missing.

### D2. Totals keep the rule of the unit read

`relationship_page` gives an exact visible total or says `unavailable`. The active requirement "Typed relationships are stored rows" in `make-vault-store-canonical` asks for this. The page read keeps the rule for each direction.

A cap on the rows that are read, with a mark that more exist, is not used. With withheld rows under the cap, the mark could tell a restricted caller that they exist. Both directions share one read budget, `READ_WAIT_SECONDS`, and the outgoing direction is read first.

For a restricted caller, two rules keep withheld rows out of that budget. They hold for `page_links` and for `relationship_page`:

- **What the caller may see is decided off the clock.** The budget stands still while a batch of rows is read and both releases of each row are decided. It runs while the links that the caller may see are checked. Withheld links can therefore not use up the lookup's time. All pauses of one budget together end after `PAUSED_SECONDS`, so that no lookup holds a worker without end. After that the reply says "unchecked". The limit lies far above the cost of any page that a person writes.
- **The budget is the lookup's own.** An unrestricted lookup gets no more than the call has left. A restricted lookup gets its full budget, because withheld rows that an earlier step of the call read could have spent the rest.

The limit of the whole call still holds. It can end a call that runs that long, as it ends every other call.

A cap on the withheld rows is no alternative. The total would then be wrong, or the reply would have to say "unchecked" because of rows that the caller may not see.

### D3. The field follows the body, not the hash

`_with_cited_by` adds its field only when the reply holds a `content_hash` and a memory reference. A window of a long extracted text holds no hash, nor does a Source page that is read without its readings. These are the pages of the files that people link. The condition is therefore a `body`, full release and no frontmatter-only read.

`op_read_memory` adds its fields after `read_memory_stored` has closed the snapshot that it opened itself. A served request holds one snapshot for the whole call. `op_read_memory` therefore holds one request snapshot for the page and its links in a direct call too.

### D4. The field stands before the frontmatter

A page read opens with `title`, `id` and `ref`. A window, and a Source without its readings, hold no `id` and open with `path`. In every form the frontmatter follows, and that of a file's page can hold an empty `ingested_into`. An agent can read that as "nothing uses this file". The field therefore stands before the frontmatter.

The page read gets no sentence at its very top. An agent would then tell the person about links on each read of a page.

### D5. A cheap look comes first when nothing is withheld

For a caller from whom nothing is withheld, the read first asks the three indexes whether an active row touches the page. It asks the same for each other page whose links the page counts (D11). When none does, nothing more is read. A page without links pays for that look only. A look that fails has told nothing, so the page then gets the sentence.

The engine (D8) takes the same look before it builds anything. A store without the table `store_relationships` can hold no stored link, so both looks find none.

A restricted caller gets no such look, because its result would show in the reply. "An unchecked reply does not tell which pages have links" is the requirement behind this. The reply must tell nothing of withheld pages. "Exceptions to the rule on withheld links" in `get-payload-shape` lists every exception. These are the reasons for them:

- **A parser pass is one state of the whole memory.** While it runs, every reply that could carry stored links says "unchecked", to every caller. The sentence names no page and gives no number. This stays so when only withheld pages are left in the pass. The caller learns that the memory is being read again, and a pass over visible pages looks the same. To leave out withheld pages, each read would have to decide the release of every page that the pass has left.
- **A store that cannot answer.** A busy store or index can end the walk back to earlier versions for every caller. The sentence then tells of the state of the memory, as in a parser pass, and names no page.
- **The time that a reply takes.** A lookup reads the withheld rows at the page before it leaves them out, so a page with many of them takes longer to answer. Padding every lookup to one fixed time would slow each read of each page, and it would still fail for a page with more rows than that time allows.
- **A page with withheld links beyond `PAUSED_SECONDS`.** The reply then says "unchecked" (D2), and without the withheld pages it would not. Without that limit, one read could hold a worker without end.
- **A replaced Source whose successor is withheld.** Its links do not show, and in a vault without the successor they would (D11). The read of that Source is refused today, for the same reason.
- **A withheld page that keeps the search for the successor from finding one page.** It has the same id, it is a card that does not match the successor, or the search could not finish because of it. The search then proves nothing (D11), so a link that the caller may see does not show. The read of the replaced Source is refused today in the same case, so the missing link tells the caller nothing new.
- **A line with the name of one that was moved to a page now withheld.** The read cannot say which of the two lines a stored link means, and it must not name the other page. It says "unchecked".
- **The limit of the look for waiting saves.** Withheld saves can fill the 256 that the look takes (D7), so an older visible one goes unnamed. Without a limit, the withheld saves would set the cost of each read.

### D6. The inbound read lists and continues

`limit` and `continuation` exist on `list_inbound_links` and serve derived mentions. Stored links use the same two arguments. A mention cursor is the path of a page. The new cursor carries a prefix that no page path has, such as `stored:`, followed by the relation type and the link id. When the rest cannot be read, `invalid_continuation` gives the refusal that every continuation shares. The read refuses before it looks at the target, so the refusal tells nothing about the target.

In a vault without a sharing policy, the read finds the target's pages only for a bare name or an Entity path. The stored part therefore looks for itself, in every vault:

1. `_link_target_pages` gives the Markdown files that the target names. For `guide.md` it gives that file, and not its page `guide-notes.md`. For a path that is no Markdown file, the path itself goes on.
2. `originals.bound_companion` gives the page beside a kept file. It knows each form of that page's name and confirms that the page names the file, so it serves every kind of kept file. A target without such a page is the page itself.

A name can fit several pages. The read keeps those that the caller may see and makes one choice for the whole reply. Without that, a withheld page of the same name would leave the written links counted and not listed, and it would make the stored links ambiguous.

`suggest_links` replies with a list, which has no place for a sentence. It therefore gives its suggestions without one when the store cannot answer. A second save of a link that exists adds no row.

### D7. Two repairs keep a stored link in the graph

**The stamps.** `stored_relationship_edge` writes no `parent_generation`, `parent_source_hash` or `parser_version`. `_interpreted` marks the edge as a semantic unit's, and `_current_record` then drops it as `invalid_generation_stamp`. No test in `tests/test_vault_store_relationships.py` calls graph context, so none shows this.

The repair gives the edge the three stamps from the structural row of its source page when the edge is interpreted. That row holds them (`structural_metadata`), and `_interpreted` has the page in hand. `_current_record` then judges the edge as it judges an authored one. The derived rows do not change, so nothing is derived again. Leaving the check out for stored links is simpler, but it would serve an edge of a page that has moved on.

The source page alone is not enough. An edit of the target page can remove the line at which the link ends, and the store derives that page later. The edge to a line therefore needs a current target page too. `Interpretations.parent` already gives the units of a page no address while its summary is not that of the stored version. `_interpreted` then cannot resolve the anchor and drops the edge, so no second check is needed.

**The release.** `GraphView.keep` admits a page of which the caller gets an excerpt only. The page read lists a link of a line only when the page that has the line is released in full. `_interpreted` applies that rule to stored edges, through the same `full_release_among`. A page that is itself the end of a link needs no more than the view's own check, as in the page read.

**The notice.** A reply can say that recent saves still wait. That count covers the whole memory, so a withheld page alone could cause the sentence. A restricted caller therefore gets it only when a stored page that it may see is among the waiting ones (`_a_visible_page_waits` in `vault_store/read.py`). The release decision that every reader uses decides about each waiting page, as the page stands now. A page that was deleted has no label left to judge, so it does not count, and such a caller is not told that the deletion still waits. The caller gets the sentence and no figure. The inbound read, graph context, search, the brief, the map, recall and the settings all use that rule. A page that waits has no derived rows, so each waiting page is decided alone. The look therefore takes one batch: the 256 newest saves, in groups of 16, until one visible page is found or the time of the request is up. The index on the revision of a queued save gives the newest ones without a sort (`_NEWEST_INTENTS` in `vault_store/derivation.py`). The newest come first, because a caller that has just saved a page is the one that misses it. The batch counts deletions too, so a queue full of them costs no more. A visible save that is older than the batch goes unnamed. The reply says nothing of that, and the cut is not recorded on the budget, because both would tell of withheld saves. A caller with full access is told from the count and pays for no look. Several parts of one reply can ask for it. The answer therefore stays with the store snapshot of the request, for the same caller under the same rules, and the pages are decided once.

**The second derivation.** When a withheld page could change where a written link leads, `GraphView._derive` resolves the linking page's written links again. It also brings back the linking page's indexed name mentions. Each graph reader keeps stored links in the indexed rows it already reads and replaces the written links that the view resolved again. This lets the reader use its existing endpoint checks and limits. A withheld link spends no place in a limit, and the links that show still pass `GraphView.edge`.

The edges that the view resolves again use the same fields in the same order as edges from the index. The order of the fields would otherwise reveal which written links the view resolved again.

### D8. The engine builds the field, and leaves to Python what it cannot decide

The read engine serves page reads as text, raw and units, and a shadow compares its whole reply with Python's. `stored_links.rs` builds the field from the snapshot from which the engine serves the page. "The stored links field has fixed parts, order and place" is the one place that names the parts and their order.

A first version of this change let the engine leave each linked page to Python. Each saved link would then have cost its two pages the faster read, and a memory with many links would have gained little from the engine.

The worker sends with each page read what the engine does not know itself: the relations that the vault defines, the headings of units, the precisions of a date, the number of items, the sentence of an unchecked page, the time limit and the day. The engine holds no list of them.

The rows, the two ends and the pages whose links a page counts follow the Python functions that D1 and D11 name. The engine looks at the three indexes first, for every page that the read can count. Where no link touches one of them, the reply has no field, and the reasons below do not arise. Two cases are exceptions, because the engine must first know which pages to look at: the corrections of a Source that it cannot follow, and a date in the place of a kept file's name.

**The time limit.** The lookup may take `READ_WAIT_SECONDS`, as in Python, and the limit also ends a statement that is still running. The engine reads the outgoing direction first. The direction that it could not finish says "unavailable", and the outcome names it. When neither direction gave a link, the reply holds the sentence. A total is therefore exact or absent. The end of the whole request still refuses the read.

**A caller with limited access.** The engine refuses such a caller before it opens the snapshot, whatever the page holds. It refuses in the same way when an access rule or a policy hides any page. So no count, order, notice, size or time of an engine reply can depend on a link that the caller may not see. Python answers these callers under D2 and D5.

**One unit.** A read of one unit shows the links that start from it in `stored_relationships`, or says that it could not look, as `_unasked_stored_relationships` does. The same rules for an end decide, and the same cases below stay with Python.

**What stays with Python.** Each of these cases has a reason of its own, and the engine gives no shorter list in place of it:

| Reason | The case | Why |
|---|---|---|
| `link_vocabulary` | The worker could not read a vocabulary of the vault, or the vault's owner chose which vocabularies apply where | The engine cannot tell which relations and headings count |
| `link_place` | An end of a link lies outside the folders whose pages the engine serves | The store does not say which rules hold there |
| `link_page` | A page at an end holds text or frontmatter that the engine does not read as Python does, or its line has a name that an address reads in another way | The engine cannot tell whether the line stands |
| `link_correction` | The corrections of a Source do not form one plain line of intact receipts | Python then finds the one that speaks |
| `unit_links` | The read of one unit, of a store that has no table of stored links | Python says that it could not look |

A page at an end that still waits for the parser is no such case. Its direction is unchecked, as in Python.

The reasons that every engine read has stay as they are. The engine leaves each read of a store that waits for a new parser (`rows_outdated`), whether or not the page has links.

### D9. The one-line observation in store mode is a correction of the specification

"Compact observations refuse other relations whole" names no mode today. `observe_memory` refuses only outside store mode, and a test holds the store behaviour for a mixed call. The delta limits that requirement to file mode. "Rich-Kind Refusals Name The Governed Kinds" repeats the refusal in two scenarios, so they get the same limit. "Store mode keeps the relations of a compact observation on its unit" writes down what the store does. No code changes.

### D10. A link by a title that ends in `.md` is no part of this change

`wikilink_page_key` removes `.md` from every link before any lookup, so a link does not find a page by such a title. A repair needs more than one more lookup. Each reader that goes from a page to the links that it can change must know the same step, and so must the check of what a caller may see. Otherwise a reply can differ between a withheld page and an absent one. A change of its own makes that repair, with a test for each of those readers.

### D11. A page counts the links of its earlier versions, and a Markdown file those of its page

`op_get` answers for a replaced Source with its successor. "A replaced Source speaks in no reply" in `durable-source-capture` promises this. Without this decision, a link to the replaced Source would be missing on the page that answers.

Both ways between the versions are bounded:

- **From the line to the page that answers.** `speaking_path` follows the corrections. It fails when the caller may not see a page on the way, and the link then does not show.
- **From a Source back to those it replaced.** A successor names the Source that it replaces in `supersedes`. `_corrected_paths` follows these names through visible pages, for `MAX_HOPS` steps at most. `Silence.covers` confirms each one. A name by id counts only the pages that the caller may see. When two of them have the id, the walk cannot tell which one was replaced. The look of D5 then takes both of them too, so a page that nothing links gets no notice. Otherwise only `incoming` says that it could not be checked. A second page that is withheld changes nothing.

A caller who sees a replaced Source but not its successor therefore gets no link to it and no link from a line of it. A vault without the successor would show those links. D5 lists this exception. Today `op_get` refuses to read that Source (`src/evermatter/commands.py` 5242), as "The caller may read only the replaced page" in `durable-source-capture` asks. A link must not name a page that the read refuses.

`speaking_path` finds a successor by the path in the correction. After a rename of the successor it looks for that page by its reference. A search that could not finish proves nothing, whether a Source could not be classified, the store could not be read or the index of identities could not answer. A search that ends at two pages with the id, or at a page whose card does not match its original, proves no more. Each of these raises `SourceCorrectionUnchecked`, and the direction says that it could not be checked. It still raises for each other fault in a correction as before, and that link does not show, because then no page answers for the Source. A restricted caller hears of neither, because the notice would tell of a link whose successor may be withheld. When a withheld page is what keeps the search from finding one page, D5 lists it as an exception. A search that finishes in spite of a Source that cannot be classified shows the link.

The promise allows no word, title or path of a replaced Source, so `linked_version` holds its reference. An anchor can be a word that a person wrote in the replaced Source, and the successor may not hold it. The item therefore shows none. A read of the exact old version is outside the promise ("The replaced file stays visible to an exact look"), so its links keep their anchors.

`_visible_relationships` finds the page that answers, so the exact unit read follows the rule too. Today that read names a replaced Source by its path, against the promise.

Only a Markdown file can be a kept file and a page at once, so only there can a link end on the file itself. `bound_companion` gives the page of the file. From the page, `bound_path` gives the file, and `bound_companion` then confirms the pair.

### D12. A delete tells about stored links, and refuses for none

`op_delete` serves the delete of a file (`delete_file`) and of a folder (`delete_directory`). Each of the two knows which paths it removes, and each checks the written links to them before anything moves. With an argument, `op_delete` asks them for the stored links too. They then call `page_links` after that check, and their result holds the field. The other callers of `delete_file` do not ask.

- **A file.** `delete_file` passes all `filing_paths` of the deletion. For a shared original these include its page, which goes to the trash with it. Any other kept file goes alone, so `delete_file` also passes the page that `bound_companion` gives. A link to a picture ends on its page, so the picture's own path would find none. When `bound_companion` fails on a malformed page, the delete still succeeds, and its reply holds `stored_links_unchecked`.
- **A folder.** `delete_directory` passes the folder's pages. It leaves out the links that start in the folder.

A refusal `INBOUND_LINKS` protects the text of other pages, which a delete would leave with a dead link. A delete breaks no text through a stored link. The store keeps the link, the audit names its lost end, and the page can come back from the trash. So the reply tells the person, and no new argument is needed to pass a refusal.

## Risks

- **The check of the source end is new code that decides what a caller may see.** Each way to fail has a scenario, and a blind review with a privacy lens reads that code.
- **A Source with a long line of corrections costs one page read for each step back.** The steps share the read budget, and `source_coverage` pays the same cost today.
- **A page that very many lines link can cost the whole read budget on each read.** Where Python answers, the reply then says that one direction, or the page, could not be checked. The engine reads the same rows sooner and still answers such a page exactly. The two then differ in what they could check, and never in a total that both give. For a restricted caller, the lookup can take longer than the budget, because the budget does not count the withheld rows (D2). The test for a page with very many links measures this.
- **One linked page whose parser row lags makes its whole direction unchecked.** The unit read has the same rule today, because a partial total would be a wrong number. A read after the row has followed is complete.
- **An agent may repeat the outcome too often.** The sentence stands in the field and not at the top of the page read.

## Order

1. The engine's part, with its parity cases, and the Python part, in one release.
2. The counts before and after, on the live store and read-only.

An undo of the Python part removes the field and leaves no trace in the store.

## Coverage

G is the `get-payload-shape` delta, E is `epistemic-graph`, S is `semantic-write-contract` and B is `agent-bootstrap-contract`.

| Requirement | Scenario | Task |
|---|---|---|
| G: A page read lists the stored links of its page | A line that uses three files | 2.1 |
| | The page of a file that a line uses | 2.1 |
| | A line that mixes a citation with another link | 2.2 |
| | Each form of the page read | 2.1 |
| | A read that serves no page body | 2.1 |
| | A page without stored links | 2.1 |
| | A vault in file mode | 2.11 |
| G: A stored link shows whichever release saved it | A link that an earlier release saved | 2.3 |
| | A link whose graph edge does not exist yet | 2.3 |
| G: The stored links field has fixed parts, order and place | The parts stand in their order | 2.1 |
| G: Each stored link stands in one direction | A link between two units of one page | 2.2 |
| | A link to a page and a link to one of its units | 2.2 |
| | A kind that only this vault defines | 2.2 |
| G: Each direction gives an exact total and its first ten links | A page with very many links | 2.7 |
| G: A reply with stored links leads with them | A page with links in one direction | 2.1 |
| G: No reply implies that a linked page is unused | A file that only a line uses | 2.1 |
| G: A page read says when its stored links could not be checked | The store is behind for a linked page | 2.8 |
| | The store is behind for a page without links | 2.8 |
| | The look itself fails | 2.8 |
| G: A direction that was not read to its end says so | Time runs out in one direction | 2.8 |
| | Time runs out and the other direction is empty | 2.8 |
| G: Both ends decide whether a stored link shows | A linked line was removed | 2.4 |
| | The linked end was removed | 2.4 |
| | A linked line was edited | 2.4 |
| | An edit changed the anchor of a linked line | 2.4 |
| | A linking page is released below full | 2.5 |
| | A line links a withheld file | 2.5 |
| | A link that the source page can no longer explain | 2.4 |
| | Another page stands at a linked path | 2.4 |
| G: A link to an earlier version counts for the page that answers | A linked Source was replaced | 2.6 |
| | The page of a line that links an earlier version | 2.6 |
| | A line links a unit of an earlier version | 2.6 |
| | The earlier version is withheld | 2.5 |
| | A read of the exact old version | 2.6 |
| G: A link whose answering page cannot be found is not checked | The page that answers for a linked Source cannot be found | 2.23 |
| | Another Source cannot be classified | 2.23 |
| G: A shared id hides which Source was replaced | Two pages have the id of a replaced Source | 2.28 |
| | Two pages have the id of a replaced Source that nothing links | 2.28 |
| | A withheld page has the id of a replaced Source | 2.28 |
| G: A kept Markdown file and its page share their stored links | A line links a Markdown file | 2.6 |
| | A line links the page of a Markdown file | 2.6 |
| G: A withheld stored link leaves no trace | One of two linking pages is withheld | 2.5 |
| | Links from a page that the caller reads in part | 2.19 |
| | Every linking page is withheld | 2.5 |
| | A withheld linking page is behind | 2.5 |
| G: Exceptions to the rule on withheld links | The successor of a linked Source is withheld | 2.5 |
| | A withheld Source hides which page answers | 2.23 |
| G: The work on withheld pages does not show in a reply | More withheld links than the read can check in its time | 2.15 |
| G: A restricted caller hears of the waiting saves that it may see | A withheld page has a save that waits | 2.17 |
| | A page that the caller may see waits beside withheld ones | 2.22, 2.25 |
| | A waiting page is withheld now or gone | 2.22 |
| G: The look for waiting saves has a limit | The caller has just saved a page beside many withheld ones | 2.26 |
| | A visible save is older than one look goes | 2.26 |
| | The time of the request ends during the look | 2.27 |
| G: An unchecked reply does not tell which pages have links | The store is behind for a restricted caller | 2.8 |
| | Only withheld pages are left in a parser pass | 2.16 |
| G: Every route of a page read decides about stored links | The engine meets a linked page | 6.1 |
| | The engine meets a page that counts the links of another page | 6.2 |
| | The engine's lookup runs out of time | 6.4 |
| | The engine meets a page without stored links | 1.1, 6.4 |
| | The engine meets a frontmatter-only read | 1.1 |
| | A link is saved between two reads | 1.3 |
| G: The read engine leaves what it cannot decide about stored links | The engine meets a link that it cannot decide | 6.3 |
| | A limited caller asks the engine | 6.5 |
| E: The inbound read lists stored links apart from wikilinks | A file that only a line uses | 2.9 |
| | Written and stored links to one page | 2.9 |
| | The store is behind for the inbound read | 2.8 |
| E: The inbound read continues its stored links | More stored links than the limit | 2.9 |
| | A continuation of derived mentions | 2.9 |
| | A damaged continuation of stored links | 2.9 |
| E: The inbound read finds the page of a linked file | The target is given by the path of the file itself | 2.9 |
| | The target is a kept Markdown file | 2.9 |
| | The target is an earlier version | 2.9 |
| | The target is a name that fits two pages | 2.9 |
| | A target that the caller may not see | 2.5 |
| E: The inbound read chooses a named page among those that the caller may see | A withheld page has the same name | 2.18 |
| E: A delete names the lines that link what it removes | A person deletes a page that only a line links | 2.10 |
| | A person deletes a file that has a page | 2.10 |
| | A person deletes a folder | 2.10 |
| | The linking page is withheld from the caller who deletes | 2.10 |
| | The store is behind for a delete | 2.10 |
| E: Graph context serves a stored link as it serves an authored one | The graph around a line with stored links | 2.12 |
| | The graph around a linked file | 2.12 |
| | The source page is not current | 2.12 |
| | One linked file is withheld | 2.12 |
| E: The graph shows a link of a line only between whole and current pages | The page of a line is released as an excerpt | 2.19 |
| | An edit removed the linked line | 2.20 |
| E: A view that derives a page again keeps its stored links | A written link to a withheld page beside a stored link | 2.13 |
| | A stored link to the withheld page too | 2.13 |
| | The other readers of the graph | 2.13 |
| E: Link suggestions count a stored link as a link | A page that a line already links | 2.14 |
| | More linked pages than a page read shows | 2.14 |
| | The store is behind for suggestions | 2.14 |
| S: Store mode keeps the relations of a compact observation on its unit | A mixed call in store mode keeps each link in one place | 5.1 |
| | A rich unit edited without its kind in store mode | 5.2 |
| S: Rich-Kind Refusals Name The Governed Kinds | Links on a compact unit name the valid kinds | 5.1 |
| | as_of on a compact unit names the valid kinds | 5.1 |
| | A kind passed as a category is named | 5.1 |
| | A vault kind is listed | 5.1 |
| S: Compact observations refuse other relations whole | A relation that is no source citation still needs a rich kind | 5.1 |
| | A source link to a note that is no captured material still needs a rich kind | 5.1 |
| | A mixed call does not half-apply | 5.1 |
| | A rich unit edited without its kind keeps its relations on the unit | 5.1 |
| B: Bootstrap Teaches The Semantic Unit Language | Bootstrap covers the whole language | unchanged |
| | Generic agent can author and retrieve observations | unchanged |
| | Bootstrap does not teach automatic semantics | unchanged |
| | Bootstrap names the provenance exception | 5.3 |

## Existing names

Each name was read at its line. The table holds the names that stood before this change.

| Name | File and line | What it does |
|---|---|---|
| `RelationshipPage`, `as_dict` | `src/evermatter/unit_edges.py` 61, 68 | Holds one page of a unit's links and gives its reply form |
| `relationship_page` | `src/evermatter/unit_edges.py` 88 | Reads the outgoing links of one unit, with an exact visible total |
| `_current_parent` | `src/evermatter/unit_edges.py` 210 | Gives the parser's row of a page, or fails when the row lags behind the page |
| `_RelationshipEndpoint.from_units` | `src/evermatter/unit_edges.py` 229 | Keeps the anchors that name exactly one unit of a page |
| `_visible_relationships` | `src/evermatter/unit_edges.py` 268 | Keeps the links whose target end the caller may see |
| `_write_visible_edges` | `src/evermatter/unit_edges.py` 368 | Judges both ends of a link for a write |
| `current_supersessions` | `src/evermatter/unit_edges.py` 593 | Gives the replacement pairs within one page |
| `incident` | `src/evermatter/vault_store/relationships.py` 130 | Streams all active links that touch a page, in no order |
| `identities_at` | `src/evermatter/vault_store/relationships.py` 180 | Gives the stored identities of the units at given anchors |
| `units_on` | `src/evermatter/vault_store/relationships.py` 200 | Gives every stored unit identity of a page, removed units included |
| `outgoing_unit_batch` | `src/evermatter/vault_store/relationships.py` 291 | Seeks the outgoing links of several units, from a cursor |
| `move_page` | `src/evermatter/vault_store/relationships.py` 619 | Lets stored links follow a page that moves |
| `_relationship_edge_batches` | `src/evermatter/vault_store/derive.py` 907 | Derives graph edges for the anchors that stand on a page |
| `require_kept` | `src/evermatter/unit_references.py` 323 | Refuses an edit that drops a linked anchor |
| `same_page_supersessions` | `src/evermatter/working_set_currency.py` 87 | Pairs the units of one page that replace each other |
| `store_unit_ids`, `store_relationships` | `src/evermatter/collection_store/schema.py` 1372, 1380 | The tables of unit identities and stored relationships |
| `store_relationships_by_source` | `src/evermatter/collection_store/schema.py` 1392 | The index of active links by source unit |
| `store_relationships_by_target_unit` | `src/evermatter/collection_store/schema.py` 1394 | The index of active links by target unit |
| `store_relationships_by_target_page` | `src/evermatter/collection_store/schema.py` 1396 | The index of active links by target page |
| `READ_WAIT_SECONDS` | `src/evermatter/vault_store/derivation.py` 84 | The time that `relationship_page` may take |
| `require_current_parser` | `src/evermatter/vault_store/read.py` 1003 | Withholds an exact answer while pages await a new parser |
| `request_snapshot` | `src/evermatter/vault_store/read.py` 1504 | Holds one store snapshot for a request |
| `resolve_current`, `speaking_path` | `src/evermatter/source_corrections.py` 614, 474 | Give the page that answers for a replaced Source |
| `silence`, `Silence.covers` | `src/evermatter/source_corrections.py` 450, 339 | Tell whether a correction replaced a page |
| `MAX_HOPS` | `src/evermatter/source_corrections.py` 22 | The most steps along a line of corrections |
| `_corrected_paths` | `src/evermatter/source_coverage.py` 176 | Gives the Sources that a Source replaced, nearest first |
| `bound_path`, `bound_companion` | `src/evermatter/originals.py` 123, 741 | Give the file of a page, and the page of a file |
| `_sidecar_paths` | `src/evermatter/preserve.py` 459 | Gives the names that the page beside a kept file can have |
| `invalid_continuation` | `src/evermatter/context_views.py` 266 | Makes the refusal that every continuation shares |
| `_unasked_stored_relationships` | `src/evermatter/commands.py` 2909 | Adds a unit's links, or the unchecked sentence, to a unit read |
| `op_suggest_links` | `src/evermatter/commands.py` 4119 | Suggests pages to link, as a list |
| `op_graph_context` | `src/evermatter/commands.py` 4199 | Serves graph context |
| `op_get` | `src/evermatter/commands.py` 5014 | Reads a page, and answers for an earlier version with another page |
| `op_delete` | `src/evermatter/commands.py` 7100 | Serves the delete of a file or a folder |
| `delete_file`, `delete_directory` | `src/evermatter/delete_file.py` 151, `delete_directory.py` 292 | Move a file or a folder to the trash |
| `filing_paths` | `src/evermatter/delete_file.py` 278 | Holds the path that the caller named, and for a shared original also its page and its file |
| `inbound_link_count` | `src/evermatter/delete_file.py` 81, `delete_directory.py` 72 | Counts the written links to what a delete removes |
| `op_list_inbound_links` | `src/evermatter/commands.py` 7343 | Serves the inbound read |
| `_link_target_pages` | `src/evermatter/commands.py` 7468 | Gives the Markdown files that a target names |
| `_without_readings` | `src/evermatter/commands.py` 9568 | Drops the hash from a Source read that leaves the readings out |
| `_window_extracted_text` | `src/evermatter/commands.py` 9591 | Serves a long extracted text as a window without a hash |
| `read_memory_stored` | `src/evermatter/commands.py` 9787 | Reads a page or a unit in one snapshot |
| `op_read_memory` | `src/evermatter/commands.py` 10011 | Serves the page read and adds the fields for agents |
| `_with_cited_by` | `src/evermatter/commands.py` 10181 | Adds the rows and plan items that cite a page |
| `_name_read` | `src/evermatter/page_names.py` 907 | Puts `title`, `id` and `ref` first in a page read |
| `graph_context`, `_current_record` | `src/evermatter/epistemic_graph.py` 14011, 14159 | Builds the graph around a seed, and checks the stamps of a unit's record |
| `stored_relationship_edge` | `src/evermatter/epistemic_graph.py` 16701 | Makes the derived graph edge of a stored link |
| `GraphView._interpreted` | `src/evermatter/epistemic_graph.py` 18769 | Reads an edge in the meaning of its source page |
| `GraphView.edge` | `src/evermatter/epistemic_graph.py` 18753 | Serves an edge only when both of its ends stand and may be seen |
| `authored_edges`, `_derive` | `src/evermatter/epistemic_graph.py` 19159, 19222 | Derive the links of a page again for one reader |
| `derived_edge_sql` | `src/evermatter/epistemic_graph.py` 13409 | Selects the rows of name mentions |
| `_merge_rederived` | `src/evermatter/epistemic_graph.py` 19654 | Puts the rows that were derived again in the place of the stored ones |
| `_edge_recall_allowed` | `src/evermatter/epistemic_graph.py` 19870 | Drops an edge with an end that recall leaves out |
| `_check_relationship_orphans` | `src/evermatter/audit.py` 5125 | Names the stored links whose end is lost |
| `structural_metadata` | `src/evermatter/semantic_index.py` 573 | Gives the structural row of a page, with the three stamps |
| `full_release_among`, `reader_view` | `src/evermatter/governance/egress.py` 10088, 13902 | Decide which pages a caller sees, in full or at all |
| `caller_restricted` | `src/evermatter/governance/egress.py` 13423 | Says whether anything could be withheld from the caller |
| the refusal and the stored split | `src/evermatter/observe_memory.py` 752, 779 | Refuses other links outside store mode, and keeps them as rows in store mode |
| `wikilink_page_key` | `src/evermatter/vault.py` 12276 | Removes `.md` and outer slashes from a link name |
| `arguments` | `native/read-engine/src/read.rs` 490 | Names the forms of a read that the engine takes |
| `units::unlinked` | `native/read-engine/src/units.rs` 1167 | Refuses the read of one linked unit |
| `corrections::follow` | `native/read-engine/src/read/corrections.rs` 150 | Follows the receipts of a replaced Source to the one that speaks now |
| `Reason::UnitLinks` | `native/read-engine/src/protocol.rs` 125 | The reason of that refusal, `unit_links` on the wire |
| the parity cases | `native/test_read_units_parity.py` 339, 364, 369 | Compare unit lists of pages that hold stored links |
| the mixed observation test | `tests/test_vault_store_relationships.py` 1249 | Holds the store behaviour that D9 writes down |
