# Design

Terms: the **kept page** stays; the **merged page** goes to `_archive` beside it. Example: "Bryony" is merged into "Bryony Vale".

## 1. The kept page claims the merged page's addresses (part A)

One commit archives the merged page, sets its status and `superseded_by`, gives it a first line that links the kept page (the **notice**), and adds an entry to a new field on the kept page. A page without an id gets one in the same commit, before the entry is written. Text and history stay.

| Key in `merged_from` | Holds |
|---|---|
| `id`, `title`, `path`, `paths` | the merged page's addresses; `paths` are its earlier paths, also those from a relayout record |
| `operation`, `by`, `at` | the merge, which call made it, and when |
| `archived`, `hash` | the archive path, and the hash of the archived page as the merge wrote it |
| `prior` | the merged page's status and `superseded_by` before the merge |
| `added` | what the merge put on the kept page outside its block (section 2); in part A, aliases |
| `anchors` | for each fact whose anchor or derived reference differs on the kept page: the old one, and the new one or nothing |

**No link is rewritten**, neither by hand nor in one call. `files.move` rewrites links today; with `merged_into` it does not. An undo then depends on no other page. *Refused:* rewrite the links. That undo refuses when any rewritten page changed since (`repoint_links.restorations`). The cost:

- Obsidian does not read claims. A link by name opens the archived page, whose notice leads on. A link that holds a folder finds no file.
- For a link through a claim, the Rust recall hands the whole request to Python, which is slower, for as long as the link exists.

**A name counts as if the merged page still stood, and leads to the kept page.** So a merge changes no link except those that led to the merged page:

| Order | Form | Which pages fit |
|---|---|---|
| 1 | full path | a live page with an id there; else the claim |
| 2 | file name | live pages and claims together |
| 3 | title, without regard to case | live pages and claims together |
| 4 | earlier file name | as today |
| 5 | trailing path or file name, without regard to case (Obsidian's rule) | live pages and claims together |

As today, the first row with a fit decides. When all fits in it lead to one page, the link opens that page. When they lead to different pages, the link is ambiguous, and a read or a new write by that name names them. So a copy that is merged into its namesake makes the name clear again. No merge and no undo moves a link to a second person who has or gets the name. One case stays as after a rename today: somebody puts a file at the old path outside Evermatter, the undo returns the page under a numbered name, and a link by the old name opens that file. The entry needs no list of names and no age. What writes a short link counts the claims too, so it writes no ambiguous one. The cost: while two people share a name, a link by that bare name opens neither, as today. *Refused:* let a claim win, or let a live page win. Each sends some link to the wrong person.

**Rows.** Paths use the `prior_paths` rows that exist. The file name, the title, the lower-case base name and the id get a row each, with the keys `stem:`, `title:`, `base:` and `memory:`. No portable path holds a colon, so no key can meet a path. A live page that holds the id wins. The commit writes all rows itself. Otherwise the id would answer "not found" until the page is derived.

**Facts.** A reference to a fact goes to the kept page and through `anchors`, in files and in the store, also for a fact that was skipped as a duplicate. A hand merge fills `anchors` by comparing the facts of the two pages. When the kept page does not hold the fact, the reference opens the page and says so. It never opens another fact.

**Reads follow, writes do not.** A write with either id of the merged page is refused and names the kept page, as for prior paths today. An undo must not find edits that somebody meant for the other page. Two answers that change nothing accept the id: the undo call (section 2), and "they are one page" for a merge of the two.

**Who can read.** A merge puts each page's name on the other. So every merge gives both pages the sensitivity classes of both, and the reply names each added class. If different people or connections could then read the two pages, the merge is refused. The check reads both pages as the commit would write them, at their new paths. A caller who may not see both gets the ordinary "not found".

**Refused before any write:** pages of different types, Sources, Evidence, a profile page, a page that changed on disk. Each refusal says what to change.

**A second person with the old name.** The old path stays reserved, and `create_entity` is refused there today, even with an accepted `distinct`. It will take the next free numbered file name and keep the title.

**Not `supersede_note` with `by`.** That call says that a conclusion changed: the old note keeps its name, its links and its id, and it takes no entity page and no draft. Two pages about one thing have nothing that changed. The merge works for every kind of page that it does not refuse, leads each old name to the kept page, and can be taken back. So the skill names one route for each case.

**Name check.** It ignores a page outside the scanned corpus. The name index keeps such pages for the egress guard. A merged page is no recall anchor while the kept page is live.

**The way back.** An undo restores exactly what stood before the merge, apart from sensitivity classes, an id that the merge gave, and text written later. So only the latest merge that the kept page took part in, as kept or as merged page, can be undone. For an earlier one the answer names the later ones and gives the undo call of the latest. If the archived page of the merge or of a later one is gone, nothing changes and the answer says so.

- If the archived page was edited, the edited text returns, without the notice and with `prior`, and the reply says so.
- An id that the merge gave stays. Replies have shown it since, so another page may cite it, and an undo changes no other page.
- An undo takes no sensitivity class away: each page comes out of it with the classes of both. So no later text and no copied line loses its protection. The reply names each class that a page did not have before the merge, and how to remove it. *Refused:* work out which class can go. Three attempts each left a path on which text lost its protection.

After a hand merge, `files.move` brings the page back. Its preflight refuses a page from `_archive` today. It will judge one as a page that enters the corpus, as recovery from the trash does. Text that was copied by hand stays, and the reply says so. For a page that `curation.merge` archived, `files.move` refuses and gives the ready `curation.revert` call.

A kept page that is merged itself passes its entries on, with `anchors` brought up to date. No reference takes two steps.

*Refused:* put the entry in `moved_from`. The undo of a move removes the newest entry there.

## 2. One call merges, one call undoes (part B)

`curation.merge(pages, keep, expected_fingerprint, why)`. Without a fingerprint it changes nothing and returns the ready call and one question: "Shall I merge Bryony into Bryony Vale? Nothing is deleted, and the old page can be brought back." The answer says to skip the question when the person has already said that the two are one. The step kind `merge-notes` and its inverse are private to the server.

**The fingerprint** binds what the question said: the two ids (the path of a page without one), titles and types. *Refused:* bind the text. Another write often comes between the question and the yes, and the person would be asked twice. The step still checks exact bytes when it commits.

**Which page stays.** The page with more inbound links, because fewer links then go through a claim; then the one with more dated facts; then the older. The question names it, and the person can choose the other. Its title stays.

**What moves over.** New text goes into one block at the end of the kept page, under the heading `From "Bryony", merged 2026-12-29`. Nothing is woven into other sections.

| Content | Rule |
|---|---|
| Sections, summary, text without a heading | in the block, in order, one heading level lower; a fact that got its category from its heading keeps it |
| Facts | whole, with date, id and anchor; one that the kept page holds is not repeated; on an anchor clash the moved fact gets a new anchor |
| Fields with one value | the kept page's value stays; the other is a dated fact in the block |
| Typed relations | in the relations section, without a new question; listed in `added` |
| Tags, aliases, list fields | union; listed in `added` |
| A relation between the two pages | left out, because it would point at itself; the reply names it |
| Pictures and files | stay where they are; the block links them |
| Links and Records rows elsewhere | not touched; `cited_by` of the kept page also asks for the merged ids |

The reply gives two values as the person knows them: "Two e-mail addresses are kept: bryony@example.org and b.vale@example.org." *Refused:* let code pick the newer one. Newer is not always right, and the loss would be silent.

A result above the page size limit is refused. The merge is one commit, so a crash leaves all of it or nothing.

**Undo.** `curation.revert` undoes only a promotion today, so this is new work. The sealed merge plan holds the block that it takes out. A copied line stays when it was edited since, or when a later fact replaces it or refers to it. The reply lists those lines and the facts added since, in plain words. *Refused:* refuse the whole undo for one edited line. Ordinary use would take the undo away.

A later chat no longer has the undo call. `curation.revert` therefore also takes the merged page, by its old id, short id, name or path, and returns the ready call.

If a file has taken the old path, the page returns under a numbered name.

## 3. A question before a second page (part C)

`create_entity` asks when an active page of the same type has a name that contains the new name, or is contained in it, in whole words. It returns the existing `identity_decision` answer with at most five candidates. The assistant usually knows the answer and asks the person only when it cannot tell. `distinct` creates the page, as today. "Bryony Hale" beside "Bryony Vale" is not asked.

## 4. Python and Rust (part A)

| Address | Python | Rust read engine |
|---|---|---|
| Path | reads `merged_from` when it derives rows | no change |
| Name | the claim steps in the link order (`vault.py`) and in the prepared lookups of `select_wikilink`; "both pages" in `page_names.py` | the same steps in `shown.rs`; `read.rs::named` and `search/links.rs` hand over a name that a claim holds, in each form |
| Memory id | `_one_owner` and the batch lookups | six lookups: `read.rs` (2), `links.rs`, `citations.rs`, `ordering.rs`, `method.rs` |
| Short id, the form in page replies | `page_names._owners_for_head`, `memory_refs.store_owners_by_prefix`: they read only the identity table and will also read the `memory:` rows | `ids_in` finds nothing, and the read is handed over |
| Fact | files: reads `anchors`; store: the merge also writes them to `store_unit_aliases`, which a read asks first, and the undo reverses those rows | `units.rs` reads that table; a fact under a claimed id with no row there is handed over |

For a memory id with no row, `read.rs` answers "not found" itself; it may hand a claimed id to Python. The set lookups must read the claim rows, because a missing page there is silent.

## 5. Cost

| Moment | Work, whatever the vault size |
|---|---|
| Read by an unknown id or name | one indexed lookup for each form of the name |
| Page created | at most 21 keyed lookups (the first six words of a name) and one name range of 20 rows |
| Merge or undo | two pages, one commit |

The name check reads every entity file today; in store mode it will use the name index.

`OWNER_SCHEMA_VERSION` does not rise: the tables are the same, and no page holds `merged_from` before the first merge. An older build that derives a kept page drops its claim rows; the audit finds such a page and derives it again.

The real-assistant check (D) runs on a subscription and costs no metered money.

## 6. Risks

- Every reader of `prior_paths` must accept the new keys. Task A.2 checks each one.
- `relocate-pages-in-one-curation-call` is still open and changes the same lane. The deltas here only add requirements, so the order of the two archives does not matter.

## 7. Later

This change does not find pairs of pages that exist already. That needs its own rules for whom to ask, the person or the assistant, and when to stay silent. The merge does not depend on it: whoever knows that two pages are one can merge them.
