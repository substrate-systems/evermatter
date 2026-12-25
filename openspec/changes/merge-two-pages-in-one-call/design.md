# Design

Terms: the **kept page** stays; the **merged page** goes to `_archive` beside it. Example: "Bryony" is merged into "Bryony Vale".

## 1. The kept page claims the merged page's addresses (part A)

One commit archives the merged page, sets its status and `superseded_by`, and adds an entry to a new field on the kept page:

`merged_from: [{id, title, path, paths, operation, added}]`

`paths` holds the merged page's earlier paths. `added` lists what the merge put on the kept page outside its block (section 2); in part A, the title and aliases that joined the kept page's `aliases`. The archived page gets a first line that links the kept page. Its text, id and history stay.

**No link is rewritten**, neither by hand nor in one call. `files.move` rewrites links today; with `merged_into` it does not. An undo then depends on no other page. *Refused:* rewrite the links. That undo refuses when any rewritten page changed since (`repoint_links.restorations`). The cost:

- Obsidian does not read claims. A link by name opens the archived page, whose first line leads on. A link that holds a folder finds no file.
- For a link through a claim, the Rust recall hands the whole request to Python, which is slower, for as long as the link exists.

**How each address resolves:**

- **Path.** `page_lineage.prior_paths` also reads `merged_from`; the existing `prior_paths` rows do the rest.
- **Name.** The file name and the title get a row `name:<name>`, tried after a live file name and before a live title. Today an old file name comes after a live title, so a second person titled "Bryony" would silently take each old `[[Bryony]]` link. When a new read or write gives that name, both pages are named.
- **Memory id.** It gets a row `memory:<id>`. A live page that holds the id wins. No portable path holds a colon, so no key can meet a path.
- **Short id**, the form in page replies. Its lookup reads only the identity table and will also read the `memory:` rows.

The commit writes these rows itself. Otherwise the id would answer "not found" until the page is derived.

**Reads follow, writes do not.** A write with either id of the merged page is refused and names the kept page, as for prior paths today. An undo must not find edits that somebody meant for the other page.

**A second person with the old name.** The old path stays reserved, and `create_entity` is refused there today, even with an accepted `distinct`. It will take the next free numbered file name and keep the title.

**Name check.** It ignores a page outside the scanned corpus. The name index keeps such pages for the egress guard. A merged page is no recall anchor while the kept page is live.

**The way back.** The move preflight refuses a page from `_archive`, because the corpus does not hold it. It will judge such a page as one that enters the corpus, as recovery from the trash does. The same commit removes the entry, the added aliases and the first line, and restores the two fields. Every link leads to "Bryony" again. Text that was copied by hand stays, and the reply says so.

*Refused:* put the entry in `moved_from`. The undo of a move removes the newest entry there.

A merged page that is merged again passes its entries to the next kept page. No reference takes two steps.

## 2. One call merges, one call undoes (part B)

`curation.merge(pages, keep, expected_fingerprint, why)`. Without a fingerprint it changes nothing and returns the question and the ready call. An offer already holds that call, so one yes needs one call. The step kind `merge-notes` and its inverse are private to the server.

**The fingerprint** binds what the question said: the two ids, titles and types, and whether the pair is recorded as two people. *Refused:* bind the text. Another write often follows the offer, and the person would be asked twice. The step still checks exact bytes when it commits.

**Which page stays.** The page with more inbound links, because fewer links then go through a claim; then the one with more dated facts; then the older. The offer names it, and the person can choose the other. Its title stays.

**What moves over.** New text goes into one block at the end of the kept page, under the heading `From "Bryony", merged 2026-12-29`. Nothing is woven into other sections.

| Content | Rule |
|---|---|
| Sections, summary, text without a heading | in the block, in order, one heading level lower; a fact that got its category from its heading keeps it |
| Facts | whole, with date, id and anchor; one that the kept page holds is not repeated; on an anchor clash the moved fact gets a new anchor and a unit alias |
| Fields with one value | the kept page's value stays; the other is a dated fact in the block |
| Typed relations | in the relations section, without a new question; listed in `added` |
| Tags, aliases, list fields | union; listed in `added` |
| A relation between the two pages | left out, because it would point at itself; the reply names it |
| Pictures and files | stay where they are; the block links them |
| Links and Records rows elsewhere | not touched; `cited_by` of the kept page also asks for the merged ids |

The reply gives two values as the person knows them: "Two e-mail addresses are kept: bryony@example.org and b.vale@example.org." *Refused:* let code pick the newer one. Newer is not always right, and the loss would be silent.

**Privacy.** The kept page takes the sensitivity classes of both. If different people or connections can read the two pages, the merge is refused. A caller who may not see both gets the ordinary "not found" and no offer.

**Refused before any write:** pages of different types, Sources, Evidence, a profile page, a result above the page size limit, a page that changed on disk. Each refusal says what to change. The merge is one commit, so a crash leaves all of it or nothing.

**Undo.** `curation.revert` undoes only a promotion today, so this is new work. The merged page always returns with its old bytes. The undo builds the block again from the archived page and removes each line that still matches, then the `added` items and the entry. A copied line stays when it was edited since, or when a later fact replaces it or refers to it. The reply lists those lines and the facts added since, in plain words. *Refused:* refuse the whole undo for one edited line. Ordinary use would take the undo away.

If a file has taken the old path, the page returns under a numbered name. If the kept page was merged again, the undo works on the page that now holds the entry. If the archived page itself is gone, the undo says so and changes nothing.

## 3. Evermatter notices (part C)

**Before a second page.** `create_entity` asks when an active page of the same type has a name that contains the new name, or is contained in it, in whole words. It returns the existing `identity_decision` answer with at most five candidates. The assistant usually knows the answer. "Bryony Hale" beside "Bryony Vale" is not asked.

**Two pages that exist.** The first sign is that one name, or an alias, contains the other. The second sign is one of these:

- The page with the shorter name mentions or plainly links the longer name.
- Both pages hold the same e-mail address, phone number or `@handle`, and no third entity page holds it.

| Signs | Goes to | What the item carries |
|---|---|---|
| Two | the person | `say`, one question, and the ready merge call |
| One, and exactly one longer name | the assistant | `check`, and a call that returns both pages; the person is asked only when the assistant finds a second sign |
| One, and several longer names | nobody | no item |

An old "Bryony" beside "Bryony Vale" is often the middle row: nothing that code can see joins the pages. **Without the assistant's check such a pair is not solved.** "Found nothing" closes the check until a second sign appears.

A typed relation between the pages, such as "knows", stops both rows. Names come from the vault and contact values are recognised by form, so no word list enters the code. *Refused:* similarity of meaning. Two colleagues have similar pages.

**The answer.** "No, two people" closes both rows for good, and so does an undo. "Not now" or no answer silences the offer for 30 days. The person can still ask for the merge.

**Where it shows.** The review family `page_merge` holds one item per pair, listed under both pages; a dated item comes first. A write carries it in `structure_suggestion` and then drops `entity_candidate`. A recall carries it in `relevant_due_refs`. These places build, copy or cut the item and need the new fields:

| Place | Today |
|---|---|
| `due_state.for_activation`, `read_engine_recall_day._due_rows` | build six fixed fields |
| `recall/day/due.rs` in the Rust engine | copies them, and records only one page as released |
| `recall_summary.DUE_ITEM_KEEP` | drops every other field |
| `mutation_terminal._structure_suggestion_kind_projection` | drops a kind that it does not know |
| `due_state.filter_relevant_refs` | checks only the anchor |
| the recall hook, `relevant_due_handling` | explain a dated item, not an offer |

An item is served only when the caller may see both pages, and both are recorded as released.

`say` is the whole question: "Bryony and Bryony Vale look like the same person. Shall I merge them into Bryony Vale? Nothing is deleted, and the old page can be brought back." That is true for the hand merge too, so part C can ship before part B. Until then the item's call opens the merge skill for the two pages, and the person sees no difference.

**When to stay silent.** The server cannot see a crisis or an unattended session. The rule travels with the offer: once per conversation, never in a crisis, never in an agent-only session. `structural_suggestions: off` turns the offer off.

## 4. Python and Rust (part A)

| Address | Python | Rust read engine |
|---|---|---|
| Path | reads `merged_from` when it derives rows | no change |
| Name | one new step in the link order (`vault.py`); "both pages" in `page_names.py` | the same step in `shown.rs`; `read.rs::named` hands over a name that a claim holds; `search/links.rs` already does, by the stem column, which the `name:` row fills too |
| Memory id | `_one_owner` and the batch lookups | six lookups: `read.rs` (2), `links.rs`, `citations.rs`, `ordering.rs`, `method.rs` |
| Short id | `page_names._owners_for_head`, `memory_refs.store_owners_by_prefix` | `ids_in` finds nothing, and the read is handed over |

For a memory id with no row, `read.rs` answers "not found" itself; it may hand a claimed id to Python. The set lookups must read the claim rows, because a missing page there is silent.

## 5. Cost

| Moment | Work, whatever the vault size |
|---|---|
| Read by an unknown id or name | one indexed lookup |
| Page created | at most 21 keyed lookups (the first six words of a name) and one name range of 20 rows |
| Entity page written | the same, five candidate pages and eight contact values; after the commit, and a failure does not harm the write |
| Merge or undo | two pages, one commit |

The name check reads every entity file today; in store mode it will use the name index. The due-state rebuild finds the pairs that exist before the release, in slices, in the background.

`OWNER_SCHEMA_VERSION` does not rise: the table is the same, and no page holds `merged_from` before the first merge. An older build that derives a kept page drops its claim rows; the audit finds such a page and derives it again. `due_state.SCHEMA_VERSION` rises by one, as for each new family.

## 6. Risks and open points

- Every reader of `prior_paths` must accept the two new keys. Task A.2 checks each one.
- `relocate-pages-in-one-curation-call` is still open and changes the same lane. The deltas here only add requirements, so the order of the two archives does not matter.
- Not known yet: how many pairs with one sign a real vault holds. Task C2.1 counts them before the rest of C2 is built.
