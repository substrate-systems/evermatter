# Design

Terms: the **kept page** stays; the **merged page** goes to `_archive` beside it. Example: "Bryony" is merged into "Bryony Vale".

## 1. The kept page claims the merged page's addresses (part A)

One commit moves the merged page to `_archive`, sets its status to archived and its `superseded_by` to the kept page, and adds one entry to a new field on the kept page:

`merged_from: [{id, title, path, paths, operation}]`

`paths` holds the earlier paths that the merged page claimed. The commit also adds the merged title and aliases to the kept page's `aliases`. The merged page keeps its text, id and history. Its move entry records the two old field values, as a move that changes fields does today.

- **Path, file name, title.** `page_lineage.prior_paths` also reads `merged_from`. The existing `prior_paths` rows then lead old links to the kept page. The Python and Rust link resolvers already read those rows. A title that differs from the file name gets its own row, `name:<title>`.
- **Memory id.** The same table gets a row with the key `memory:<id>`. No portable vault path holds a colon, so neither key can meet a path.
- **Order.** A live page that holds the id, path or name wins. A claim answers only when no live page does.
- **No gap.** The commit writes these rows itself with `replace_prior_rows`. Otherwise the id would answer "not found" until the page is derived.
- **Reads follow, writes do not.** A write with the merged id is refused, and the refusal names the kept page. This is the present rule for prior paths. An undo must not find edits that somebody meant for the other page.
- **Names.** `claimed_names` ignores a page outside the scanned corpus. The name index keeps such pages, because the egress guard needs their names. A merged page is no recall anchor while the kept page is live.
- **The way back.** The move preflight refuses a page from `_archive` because the corpus does not hold it. It will judge such a page as one that enters the corpus, as recovery from the trash does. In the same commit, the move takes the entry off the kept page and restores the two fields. Text that was copied stays, and the reply says so.

*Refused:* leave the merged page in place with `superseded_by`. Its path, file name, title and id would stay live, and every reader in both languages would need a redirect. *Refused:* put the entry in `moved_from`. The undo of a move removes the newest `moved_from` entry, so a merge would break it.

**A merged page that is merged again.** If "Bryony Vale" later merges into another page, its entries are copied to that page. No reference takes two steps.

## 2. One call merges (part B)

`curation.merge(pages, keep, expected_fingerprint, why)`. Without a fingerprint it changes nothing and returns the question and the ready call, with `keep` and the fingerprint filled in. An offer already holds that call, so one yes needs one call.

The step kind `merge-notes` and its inverse are private to the server, as `remove-relation` is. An agent's plan cannot name them. The plan holds that step, then the existing `repoint-links` steps.

**The fingerprint binds what the question said:** the two ids, titles and types, and whether the pair is recorded as two people. It does not bind the text. *Refused:* bind the bytes. The write that shows the offer is often followed by another, and the person would be asked twice. Each step still checks exact bytes when it commits.

**Which page stays.** The page with more inbound links, then more dated facts, then the older one. The offer names it, and the person can choose the other. The kept page keeps its title. *Refused:* always keep the longer name. It would rewrite more links, and the longer name works as an alias anyway.

**What moves over:**

| Content | Rule |
|---|---|
| Sections | to the section with the same heading, else to the end; a line that the kept page already holds is not repeated |
| Text before the first heading | under a heading with the merged page's title |
| Units | keep id and anchor; on a clash the moved unit gets a new anchor, and the existing unit alias leads the old reference to it |
| Tags, aliases, list fields | union |
| Fields with one value | the kept page's value stays; the other becomes a dated observation that links the merged page |
| Two units with one category and one label | both stay, each with its own date |
| Relations and plain links | carried without a new question: the store already holds them |
| A relation between the two pages | left out, because it would point at itself; the reply names it |
| Pictures and files | stay where they are; the links move |
| Links from pages | rewritten in batches; append-only pages and Records rows keep their bytes, and the claim resolves them |
| Citations | `cited_by` of the kept page also asks for the merged ids |

The reply names each field or label that has two values. *Refused:* let code pick the newer value. Newer is not always right, and the loss would be silent.

**Privacy.** The kept page takes the sensitivity classes of both pages. If different people or connections can read the two pages, the merge is refused. *Refused:* "the stricter sharing wins". Somebody would lose a page without a word. A caller who may not see both pages gets the ordinary "not found" and no offer.

**What is refused.** Pages of different note or entity types, Sources, Evidence, a profile page, and a result above the page size limit. Each refusal says what to change.

**Obsidian.** A page that changed on disk refuses the merge before anything is written. If Obsidian saves the old file again after the merge, that file is an ordinary page and wins its address. It can be offered again.

**A crash.** The first commit holds both pages, the claims and the archive move. Before it, nothing changed. After it, every old address already works, and the same call finishes the link rewriting.

**Undo.** The reply holds a ready `curation.revert` call, and `merged_from` names the operation, so a later session can undo too. The merged page returns with its exact bytes. From the kept page, the undo removes what the merge added. Facts added since stay, and the reply lists them, because some may belong to the other page. If a line that the merge wrote was edited since, the undo refuses, names the line and changes nothing. A later merge has to be undone first. *Refused:* undo only while the kept page is unchanged. That undo would die with the next fact.

## 3. Evermatter notices (part C)

**Before a second page.** `create_entity` asks when an active page of the same entity type has a name that contains the new name, or is contained in it, in whole words. It returns the existing `identity_decision` answer with at most five candidates. The question goes to the assistant, which usually knows the answer from the conversation. A wrong question costs one more call and no attention of the person. "Bryony Hale" beside "Bryony Vale" is not asked.

**Two pages that exist.** An offer goes to the person, so it needs two signals:

1. One name contains the other, or an alias does.
2. One of these:
   - The page with the shorter name mentions or plainly links the longer name.
   - Both pages hold the same e-mail address, phone number or `@handle`, and no third entity page holds it.

No offer comes when a typed relation joins the two pages, such as "knows". None comes when the shorter page names two longer candidates. `name_mentions` finds the mention from the vault's own names, and contact values are recognised by their written form. So no word list enters the code. One wrong case stays: "Bryony" is a colleague whose page mentions "Bryony Vale". One "no" ends it. *Refused:* similarity of meaning. Two colleagues have similar pages.

**The answer.** "No, two people" dismisses the item, and so does the undo of a merge. The item's own fingerprint holds only the two ids, so no edit reopens it. The person can still ask for the merge. A `distinct` that the assistant marks as the person's own answer does the same at creation. "Not now" or no answer snoozes the offer for 30 days.

**Where it shows.** The review family `page_merge` holds one item per pair, listed under both pages. It is a backlog, so a dated item comes first.

- A write carries it in `structure_suggestion`, which holds one question. That reply then drops `entity_candidate`.
- A recall carries it in `relevant_due_refs`, which holds one item for the pages that the turn reached. The item gets one new optional field, `say`.

`say` is the whole question: "Bryony and Bryony Vale look like the same person. Shall I merge them into Bryony Vale? Nothing is deleted, and it can be undone." The assistant asks it in the person's language.

**When to stay silent.** The server cannot see a crisis or an unattended session. The rule therefore travels with the offer, as it does with the agenda: once per conversation, never in a crisis, never in an agent-only session. `structural_suggestions: off` turns the offer off.

## 4. Python and Rust

| | Python | Rust read engine |
|---|---|---|
| Path, file name, title claims | reads `merged_from` when it derives rows | no change: it reads the rows |
| Memory id | `_one_owner` and the batch lookups | six lookups on `identities`: `read.rs` (2), `links.rs`, `citations.rs`, `ordering.rs`, `method.rs` |
| Offer in recall | builds the row | copies `say` |

Part A must include the Rust half. For an id with no row, `read.rs` answers "not found" itself and does not ask Python. The page read may hand a claimed id to Python. The set lookups must read the claim rows, because a missing page there is silent.

## 5. Cost

| Moment | Work, whatever the vault size |
|---|---|
| Read by an unknown id | one indexed lookup |
| Page created | for the first six words of a name: at most 21 keyed lookups and one name range of 20 rows |
| Entity page written | the same, at most five candidate pages and eight contact values; it runs after the commit and can fail without harm to the write |
| Merge | two pages, then link rewriting in the request's time budget |

`claimed_names` reads every entity file today. In store mode it will use the name index and the pages that wait for derivation. Pages that exist before the release are checked by the due-state rebuild, in slices, in the background.

`OWNER_SCHEMA_VERSION` does not rise. The table is the same, and no page holds `merged_from` before the first merge. An older build that derives a kept page drops its claim rows. The audit finds such a page and derives it again. `due_state.SCHEMA_VERSION` rises by one, as for each new family; only that projection rebuilds.

## 6. Risks and open points

- The `prior_paths` readers for sensitivity lineage and the graph must accept the `memory:` and `name:` keys. Task A.2 checks each reader.
- Obsidian opens the archived file for a short link that is not rewritten yet. That page links the kept one.
- `relocate-pages-in-one-curation-call` is still open and changes the same lane. The deltas here only add requirements, so the order of the two archives does not matter.
- Not verified: how a very common first name behaves in a large vault. Past 20 longer names, only a mention or a plain link finds the pair.
