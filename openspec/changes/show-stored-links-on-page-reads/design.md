# Design

The spec deltas state what each reader does. This file says how, why and in which order, and it names requirements by title. "A page read lists the stored links of its page" defines the term "stored link". Line numbers are those of the commit that this change starts from.

## Context

In store mode, `observe_memory` keeps links of a unit as rows of `store_relationships`, and the page's text does not hold those links. `make-vault-store-canonical` decided this (its design decision D10), and this change does not reopen it.

Today these readers behave as follows:

- An exact unit read lists the first ten outgoing links of the unit (`_unasked_stored_relationships`). It lists no incoming link.
- A page read calls no reader of these rows, except for the replacement pairs within the page that its unit list uses (`current_supersessions`).
- The inbound read measures wikilinks and derived mentions. For a page that only stored links reach, it answers with an empty `inbound` and a `count` of 0.
- `suggest_links` leaves out only the pages that the note's wikilinks name.
- Graph context drops every stored link. The derived edge exists, but it lacks three stamps that `graph_context` requires of a unit's edge (D7).

## Goals and non-goals

**Goals:** the outcomes of the requirements in the three spec deltas.

**Non-goals.** These keep their present behaviour:

- the audit of Entity pages without links, `ingested_into` and `cited_by`;
- the previews of a move or a delete;
- a brief, which reads its links from the graph;
- the exact unit read, which lists outgoing links only;
- `read_guarded_note`, a service command that reads one note to guard a write;
- the vocabulary: the change adds no relation type and branches on none.

## Decisions

### D1. One function reads the rows when the page is read

To be built: `unit_edges.page_links`, beside `relationship_page`. It reads both directions of one page. For each direction it returns the visible items, the exact total, the next cursor and the set of linked pages. The page read, the inbound read and `suggest_links` call it.

- It uses the frame of `relationship_page`: the read budget, the release decision context, the request snapshot and the parser check.
- Outgoing rows come from `units_on` and `outgoing_unit_batch`, which exist.
- To be built: `relationships.incoming_at`, for the incoming rows. It seeks `store_relationships_by_target_unit` and `store_relationships_by_target_page` in the item order of "Each direction gives an exact total and its first ten links". `incident` reads the same rows, but in no order and without a bound.
- `_visible_relationships` judges the target end only. To be built: a parameter that names the end to judge, so that incoming rows are judged at their source end. `_write_visible_edges` judges both ends already, for writes.

The links come from the rows, but the check of an end reads the parser's row of that page, as the unit read does (`_current_parent`). When that row lags behind the page, the direction is unchecked.

Alternatives that lost:

- **Read the derived graph.** Its edges follow the store with a delay, so a link would be missing just after its save.
- **Write the links into the page's text.** This reverses D10 of `make-vault-store-canonical`, and links saved earlier would need an edit.
- **Derive the links into the inbound index.** This needs a new store version. The previews of a move would also receive links that have no text to rewrite.
- **Call `relationship_page` for each unit.** The number of reads grows with the page, and incoming links stay missing.

### D2. Totals keep the rule of the unit read

`relationship_page` gives an exact visible total or says `unavailable`. The active requirement "Typed relationships are stored rows" in `make-vault-store-canonical` asks for this. The page read keeps the rule for each direction.

A cap on the rows that are read, with a mark that more exist, is not used. With withheld rows under the cap, the mark could tell a restricted caller that they exist. Both directions share one read budget, `READ_WAIT_SECONDS`, and the outgoing direction is read first.

### D3. The field follows the body, not the hash

`_with_cited_by` adds its field only when the reply holds a `content_hash` and a memory reference. A window of a long extracted text holds no hash, nor does a Source page that is read without its readings. These are the pages of the files that people link. The condition is therefore a `body`, full release and no frontmatter-only read.

`op_read_memory` adds its fields after `read_memory_stored` has closed the snapshot that it opened itself. A served request holds one snapshot for the whole call. To be built: `op_read_memory` holds one request snapshot for the page and its links in a direct call too.

### D4. The field stands before the frontmatter

A page read opens with `title`, `id` and `ref`. The frontmatter of a file's page can hold an empty `ingested_into`, and an agent can read that as "nothing uses this file". The field therefore stands before the frontmatter.

The page read gets no sentence at its very top. An agent would then tell the person about links on each read of a page.

### D5. A cheap look comes first when nothing is withheld

For a caller from whom nothing is withheld, the read first asks the three indexes whether an active row touches the page. When none does, nothing more is read. A page without links pays for that look only.

The engine's look (D8) asks the same question. The two routes therefore agree on which pages can have the field or the sentence. A store without the table `store_relationships` can hold no stored link, so both looks find none.

A restricted caller gets no such look, because its result would show in the reply. "An unchecked reply does not tell which pages have links" is the requirement behind this. The read budget remains a side channel: many withheld rows can use it up. The unit read has the same property today. The blind review with the privacy lens decides whether it is acceptable here.

### D6. The inbound read lists and continues

`limit` and `continuation` exist on `list_inbound_links` and serve derived mentions. Stored links use the same two arguments. A mention cursor is the path of a page. The new cursor carries a prefix that no page path has, such as `stored:`, followed by the relation type and the link id.

In a vault without a sharing policy, the read finds the target's pages only for a bare name or an Entity path. `_link_target_pages` finds the page of any path, the path of a file included, and the stored part calls it in every vault.

`suggest_links` replies with a list, which has no place for a sentence. It therefore gives its suggestions without one when the store cannot answer. A second save of a link that exists adds no row.

### D7. The graph edge takes the stamps of its source page

`stored_relationship_edge` writes no `parent_generation`, `parent_source_hash` or `parser_version`. `_interpreted` marks the edge as a semantic unit's, and `_current_record` then drops it as `invalid_generation_stamp`. No test in `tests/test_vault_store_relationships.py` calls graph context, so none shows this.

The repair gives the edge the three stamps from the structural row of its source page when the edge is interpreted. That row holds them (`structural_metadata`), and `_interpreted` has the page in hand. `_current_record` then judges the edge as it judges an authored one. The derived rows do not change, so nothing is derived again. Leaving the check out for stored links is simpler, but it would serve an edge of a page that has moved on.

### D8. The engine leaves a linked page to Python, and does so first

The read engine serves page reads as text, raw and units, and a shadow compares its whole reply with Python's. `units::unlinked` refuses the read of one linked unit with `Reason::UnitLinks`. The engine gets the same refusal for a page, with the look that "Every route of a page read decides about stored links" describes. The engine already leaves every vault with a sharing policy to Python, so it never answers a restricted caller.

`native/test_read_units_parity.py` compares unit lists of pages that hold stored links ("stored", "told twice" and "an address that is taken"). With the Python part first, those comparisons fail. The engine part therefore merges first, and the three cases become refusals. This order is safe: a refusal costs time and changes no reply.

The engine's owner ports the field later, outside this change. "The stored links field has fixed parts, order and place" is the one place that names the parts and their order.

### D9. The one-line observation in store mode is a correction of the specification

"Compact observations refuse other relations whole" names no mode today. `observe_memory` refuses only outside store mode, and a test holds the store behaviour for a mixed call. The delta limits that requirement to file mode. "Rich-Kind Refusals Name The Governed Kinds" repeats the refusal in two scenarios, so they get the same limit. "Store mode keeps the relations of a compact observation on its unit" writes down what the store does. No code changes.

### D10. A title that ends in `.md` needs no new requirement

`wikilink_page_key` removes `.md` from every link before any lookup, so the title lookup asks for another title. Two requirements already promise that the title is found: "A shown link title is accepted in an edit and in an observation" and "One Display-Title Resolution Contract". The repair is restorative.

The present lookups run first, in their present order. When they find nothing and the typed name ends in `.md`, the title lookup runs once more with the name as typed. No link that resolves today can change its target. A link that was saved unresolved stays so until the next save of its page. The engine holds three copies of the name rule, and they change in the same pull request.

## Risks

- **The check of the source end is new code that decides what a caller may see.** Each way to fail has a scenario, and a blind review with a privacy lens reads that code.
- **A page that very many lines link can cost the whole read budget on each read.** The reply then says that one direction could not be checked. The test for a page with very many links measures this.
- **One linked page whose parser row lags makes its whole direction unchecked.** The unit read has the same rule today, because a partial total would be a wrong number. A read after the row has followed is complete.
- **An agent may repeat the outcome too often.** The sentence stands in the field and not at the top of the page read.

## Order

1. The engine part, with its parity cases, on `main`.
2. The Python part: failing tests, then the code.
3. The counts before and after, on the live store and read-only.

An undo of the Python part removes the field and leaves no trace in the store.

## Coverage

G is the `get-payload-shape` delta, E is `epistemic-graph` and S is `semantic-write-contract`.

| Requirement | Scenario | Task |
|---|---|---|
| G: A page read lists the stored links of its page | A line that uses three files | 2.1 |
| | The page of a file that a line uses | 2.1 |
| | A line that mixes a citation with another link | 2.2 |
| | Each form of the page read | 2.1 |
| | A read that serves no page body | 2.1 |
| | A page without stored links | 2.1 |
| | A vault in file mode | 2.8 |
| G: A stored link shows whichever release saved it | A link that an earlier release saved | 2.3 |
| | A link whose graph edge does not exist yet | 2.3 |
| G: The stored links field has fixed parts, order and place | The parts stand in their order | 2.1 |
| G: Each stored link stands in one direction | A link between two units of one page | 2.2 |
| | A link to a page and a link to one of its units | 2.2 |
| | A kind that only this vault defines | 2.2 |
| G: Each direction gives an exact total and its first ten links | A page with very many links | 2.5 |
| G: A reply with stored links leads with them | A page with links in one direction | 2.1 |
| G: No reply implies that a linked page is unused | A file that only a line uses | 2.1 |
| G: A page read says when its stored links could not be checked | The store is behind for a linked page | 2.6 |
| | The store is behind for a page without links | 2.6 |
| | The look itself fails | 2.6 |
| G: A direction that was not read to its end says so | Time runs out in one direction | 2.6 |
| | Time runs out and the other direction is empty | 2.6 |
| G: A stored link shows only to a caller that may see both ends | A linking page is released below full | 2.4 |
| | A line links a withheld file | 2.4 |
| | A link that the source page can no longer explain | 2.4 |
| | Another page stands at a linked path | 2.4 |
| | A linked Source was replaced | 2.4 |
| G: A withheld stored link leaves no trace | One of two linking pages is withheld | 2.4 |
| | Every linking page is withheld | 2.4 |
| G: An unchecked reply does not tell which pages have links | The store is behind for a restricted caller | 2.6 |
| G: Every route of a page read decides about stored links | The engine meets a linked page | 1.1 |
| | The engine meets a page without stored links | 1.1 |
| | The engine meets a frontmatter-only read | 1.1 |
| | A link is saved between two reads | 1.3 |
| E: The inbound read lists stored links apart from wikilinks | A file that only a line uses | 2.7 |
| | Written and stored links to one page | 2.7 |
| | The store is behind for the inbound read | 2.6 |
| E: The inbound read continues its stored links | More stored links than the limit | 2.7 |
| | A continuation of derived mentions | 2.7 |
| E: The inbound read finds the page of a linked file | The target is given by the path of the file itself | 2.7 |
| | The target is a name that fits two pages | 2.7 |
| | A target that the caller may not see | 2.4 |
| E: Graph context serves a stored link as it serves an authored one | The graph around a line with stored links | 2.9 |
| | The graph around a linked file | 2.9 |
| | The source page is not current | 2.9 |
| | One linked file is withheld | 2.9 |
| E: Link suggestions count a stored link as a link | A page that a line already links | 2.10 |
| | More linked pages than a page read shows | 2.10 |
| | The store is behind for suggestions | 2.10 |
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

## Existing names

Each name was read at its line. A name that D1 to D10 call "to be built" does not exist yet.

| Name | File and line | What it does |
|---|---|---|
| `RelationshipPage`, `as_dict` | `src/evermatter/unit_edges.py` 61, 68 | Holds one page of a unit's links and gives its reply form |
| `relationship_page` | `src/evermatter/unit_edges.py` 88 | Reads the outgoing links of one unit, with an exact visible total |
| `_current_parent` | `src/evermatter/unit_edges.py` 210 | Gives the parser's row of a page, or fails when the row lags behind the page |
| `_visible_relationships` | `src/evermatter/unit_edges.py` 268 | Keeps the links whose target end the caller may see |
| `_write_visible_edges` | `src/evermatter/unit_edges.py` 368 | Judges both ends of a link for a write |
| `current_supersessions` | `src/evermatter/unit_edges.py` 593 | Gives the replacement pairs within one page |
| `incident` | `src/evermatter/vault_store/relationships.py` 130 | Streams all active links that touch a page, in no order |
| `units_on` | `src/evermatter/vault_store/relationships.py` 200 | Gives the stored unit identities of a page |
| `outgoing_unit_batch` | `src/evermatter/vault_store/relationships.py` 291 | Seeks the outgoing links of several units, from a cursor |
| `store_unit_ids`, `store_relationships` | `src/evermatter/collection_store/schema.py` 1372, 1380 | The tables of unit identities and stored relationships |
| `store_relationships_by_source` | `src/evermatter/collection_store/schema.py` 1392 | The index of active links by source unit |
| `store_relationships_by_target_unit` | `src/evermatter/collection_store/schema.py` 1394 | The index of active links by target unit |
| `store_relationships_by_target_page` | `src/evermatter/collection_store/schema.py` 1396 | The index of active links by target page |
| `READ_WAIT_SECONDS` | `src/evermatter/vault_store/derivation.py` 84 | The time that `relationship_page` may take |
| `require_current_parser` | `src/evermatter/vault_store/read.py` 1003 | Withholds an exact answer while pages await a new parser |
| `request_snapshot` | `src/evermatter/vault_store/read.py` 1504 | Holds one store snapshot for a request |
| `_unasked_stored_relationships` | `src/evermatter/commands.py` 2909 | Adds a unit's links, or the unchecked sentence, to a unit read |
| `op_suggest_links` | `src/evermatter/commands.py` 4119 | Suggests pages to link, as a list |
| `op_graph_context` | `src/evermatter/commands.py` 4199 | Serves graph context |
| `op_list_inbound_links` | `src/evermatter/commands.py` 7343 | Serves the inbound read |
| `_link_target_pages` | `src/evermatter/commands.py` 7468 | Finds the pages that a target names, also by the path of a file |
| `_without_readings` | `src/evermatter/commands.py` 9568 | Drops the hash from a Source read that leaves the readings out |
| `_window_extracted_text` | `src/evermatter/commands.py` 9591 | Serves a long extracted text as a window without a hash |
| `read_memory_stored` | `src/evermatter/commands.py` 9787 | Reads a page or a unit in one snapshot |
| `op_read_memory` | `src/evermatter/commands.py` 10011 | Serves the page read and adds the fields for agents |
| `_with_cited_by` | `src/evermatter/commands.py` 10181 | Adds the rows and plan items that cite a page |
| `_name_read` | `src/evermatter/page_names.py` 907 | Puts `title`, `id` and `ref` first in a page read |
| `graph_context`, `_current_record` | `src/evermatter/epistemic_graph.py` 14011, 14159 | Builds the graph around a seed, and checks the stamps of a unit's record |
| `stored_relationship_edge` | `src/evermatter/epistemic_graph.py` 16701 | Makes the derived graph edge of a stored link |
| `GraphView._interpreted` | `src/evermatter/epistemic_graph.py` 18769 | Reads an edge in the meaning of its source page |
| `structural_metadata` | `src/evermatter/semantic_index.py` 573 | Gives the structural row of a page, with the three stamps |
| `full_release_among`, `reader_view` | `src/evermatter/governance/egress.py` 10088, 13902 | Decide which pages a caller sees, in full or at all |
| `caller_restricted` | `src/evermatter/governance/egress.py` 13423 | Says whether anything could be withheld from the caller |
| the refusal and the stored split | `src/evermatter/observe_memory.py` 752, 779 | Refuses other links outside store mode, and keeps them as rows in store mode |
| `title_key` | `src/evermatter/vault.py` 1196 | Gives the key under which a title is found |
| `wikilink_key_stages` | `src/evermatter/vault.py` 11395 | Gives the lookups of a link name, in order |
| `wikilink_page_key` | `src/evermatter/vault.py` 12276 | Removes `.md` and outer slashes from a link name |
| `_normalize_wikilink` | `src/evermatter/vault.py` 12502 | Resolves a link name to a page for a save |
| `arguments` | `native/read-engine/src/read.rs` 490 | Names the forms of a read that the engine takes |
| `units::unlinked` | `native/read-engine/src/units.rs` 1109 | Refuses the read of one linked unit |
| `Reason::UnitLinks` | `native/read-engine/src/protocol.rs` 125 | The reason of that refusal, `unit_links` on the wire |
| the engine's name rule | `native/read-engine/src/shown.rs` 531, `links.rs` 207, `search/links.rs` 146 | The three copies of the link name rule |
| the parity cases | `native/test_read_units_parity.py` 339, 364, 369 | Compare unit lists of pages that hold stored links |
| the mixed observation test | `tests/test_vault_store_relationships.py` 1249 | Holds the store behaviour that D9 writes down |
