# Tasks

Each part ships alone. A and C1 are on `main` on 29 December 2026. B and C2 follow, in either order: C2 needs A, and uses the hand merge until B is there. B is built only in the shape of the design: one block, one commit, no link rewriting. B changes stored text in both directions, so it gets two blind reviews.

Each part's PR adds one file under `user-notes/`, as `user-notes/README.md` says, and keeps the skill text generic. Tests use invented names only.

## A. The hand merge works

- [ ] A.1 Read `merged_from` in `page_lineage`: the entry of the design, and its claims for path, earlier paths, file name, title and id; protect the field; reserve it in the page field registry. Test: a forged entry on create, patch and full rewrite refuses; an entry gives the expected rows, also for a path that only a relayout record holds under the merged id.
- [ ] A.2 Add the `stem:`, `title:`, `base:` and `memory:` rows and check every reader of `prior_paths` with them (`prior_claims`, `sensitivity_lineage`, `epistemic_graph`, `derive`, `relayout_rows`, the audit). Test: each reader gives the same answer with and without the rows, except the id and name lookups.
- [ ] A.3 Follow the claim in the Python id lookups for reads, and refuse it in writes with the kept page's name. Do the same for the short id (`_owners_for_head`, `store_owners_by_prefix`). Test, each with the memory id and with the short id: read, refused write, a hidden kept page, a live page that holds the id, a read before the kept page is derived. Test also a batch read.
- [ ] A.4 Do the same in `native/read-engine`: hand over or answer in `read.rs`, and read the claim rows in the set lookups (`read.rs`, `links.rs`, `citations.rs`, `ordering.rs`, `method.rs`). Test: one parity case for each lookup against Python, and one for the short id, which `ids_in` hands over.
- [ ] A.5 Match a claim in the order of the design, by full path, file name, title and trailing path, in `vault.py`, in the prepared lookups of `select_wikilink`, in `shown.rs` and in `search/links.rs`. Name both pages when a read or a new write gives a name that a claim and a live title hold; `read.rs::named` hands such a read over. Test, in both engines: each form of a link that resolves before the merge resolves after it, by the title in lower case and by the trailing path too; a live page wins in each row where the design says so; an old `[[Bryony]]` link after a second person "Bryony" exists, and after that page is merged into a third; a title that differs from the file name; a page that was only moved keeps today's order.
- [ ] A.6 Let `create_entity` with an accepted `distinct` take the next free numbered file name when the path is reserved. Test: merge, then create a second "Bryony" with `distinct`; without `distinct` it is still questioned; the undo afterwards gives the first page its old path.
- [ ] A.7 Let the name check count only live pages in the corpus, and read the name index and the waiting pages in store mode instead of every entity file. Keep archived names for the egress guard. Test: the alias after the archive move, a stale path, a live namesake, the guard's own test, and the number of files read.
- [ ] A.8 Drop a merged page from the recall anchors while its kept page is live. Test: a turn that names "Bryony" reaches the kept page only.
- [ ] A.9 Add `merged_into` to `files.move`, with the checks that bind every merge.
  - Before any write, refuse different access, different types, Sources, Evidence, a profile page and a changed file on disk. Test: each refusal writes nothing; a class on either page is on both after the merge; a connection that may not read one page finds its title, alias, path and id nowhere, whichever page is kept; a caller who sees one page gets the "not found" answer.
  - In one commit: a missing id, the archive move, status, `superseded_by`, notice, aliases, classes, the entry and its rows, and no change to any other page. Take the archived status from the status registry by its class. Test: a failure at each stage leaves both pages unchanged; a page without an id, on either side; a page that links "Bryony" keeps its bytes, and the preview says so.
  - Fill `anchors` by comparing the facts of the two pages, and follow it in reads. Test, in both engines, in files and in the store: a fact copied under its anchor, one that stands under another anchor, and one that was not copied while the kept page uses its anchor.
- [ ] A.10 Let a page leave `_archive`, judged as a page that enters the corpus, and undo a hand merge in the same commit by the rules of the design. Test: there and back gives the first bytes, except lineage and a new id; an old link, the id, the short id and a fact reference lead to "Bryony" again, also when the linking page was edited in between; an edited archived page returns with its edit; for a chain and for two pages merged into one, the earlier undo refuses with the call of the latest, and the undos in reverse order give the first bytes; an added class stays, also when the text was copied before the move.
- [ ] A.11 Let the audit list a `merged_from` entry whose claim rows are missing and derive that page again. Test: delete the rows, run the audit, read the id.
- [ ] A.12 Rewrite step 6 of the `evermatter-merge` skill for `merged_into`. Leave out the separate status call, say that links in other pages stay as they are, and say how to bring the page back from its old name.
- [ ] A.13 Outcome check on a running store with both read engines: do the skill's hand merge on two invented pages, then read the old name, link, id and short id, add a fact, create a second person with the old name, and move the page back. Record each answer in the PR.

## B. One call merges, one call undoes

- [ ] B.1 Build the block from the merged page, and the items that go outside it. Test: one case for each row of the design's table, a page without headings, a fact that takes its category from its heading, and a page that already holds a block from an earlier merge.
- [ ] B.2 Keep unit ids and anchors, with `unit_fold` and `vault_store/unit_anchors.py`, and fill `anchors` from the merge itself. Test, in both engines, in files and in the store: an anchor clash, a fact skipped as a duplicate under another anchor or under none, and a second merge that changes the anchor again.
- [ ] B.3 Add the private step `merge-notes` and its inverse, committed as one step, with the checks of A.9. Seal the block in the plan for the undo. Test: a stop before and after the commit, a second run of the same call, and an agent plan that names the step.
- [ ] B.4 Add `curation.merge`: the question without a fingerprint, the merge with one, and `keep`. Test: one call for the whole merge, a fact added between offer and yes, and a page renamed in between.
- [ ] B.5 Refuse a result above the page size limit. Test: this refusal and each one of A.9 write nothing.
- [ ] B.6 Teach `curation.revert` to undo a merge. Today it knows only promotions (`promotion_revert.py`), so add the second kind to the command, its arguments and its public form, and let it find the undo call by the merged page's old id, short id, name or path. Let `files.move` refuse such a page with that call. Test: each case of A.10 through this command, a fact reference of the returned page included; an added class goes here, but stays when the kept page was changed or the caller may not remove it; that refusal; an edited line; a line that a later fact replaces; a line that another page refers to; a fact added since; a taken path; two merged pages with one name; an archived page that is gone.
- [ ] B.7 Let `cited_by` of the kept page ask for its merged ids. Test: a Records row and a plan item that link the merged page.
- [ ] B.8 Write the replies: the sentence first, two values named as values and never as a field name, the undo call ready, the rest in diagnostics. Replace step 6 of the skill with the one call, and put that call in the open offers of C2.
- [ ] B.9 Outcome check on a running store: merge two invented pages with links, a picture, a Records row and two e-mail addresses; add a fact; undo. Compare the bytes and record them in the PR.

## C. Evermatter notices

### C1. Before a second page (needs nothing from A, B or C2)

- [ ] C1.1 Find names that contain, or are contained in, the new name with keyed lookups, for one entity type. Test: whole words only, case and accents as the resolver reads them, the row limits, and "Bryony Hale" beside "Bryony Vale".
- [ ] C1.2 Return them in the existing identity decision of `create_entity`, and in the proposal of a plan with a `create-entity` step. Test: `distinct` with the current fingerprint creates the page.

### C2. Two pages that exist (needs A)

- [ ] C2.1 Before the rest of C2, count on one real vault, read-only, for every entity type, because C1 asks for each: the pairs with a shared contact value, the pairs that only a name joins, and the names that fit several longer ones. The numbers stay private and never enter this repository. If the middle group would bring more than one check on an ordinary day, serve it in write replies only and not in recall.
- [ ] C2.2 Decide a pair, with `name_mentions` for the hint and contact values recognised by form. Add no word list. Test: every scenario of the offer and check requirements, and an organisation pair.
- [ ] C2.3 Add the family `page_merge` to the audit, the due state and the review queue, found from either page, with the background pass for old pairs. Test: a write settles it, a no survives edits, "found nothing" gives way to a shared contact value, a merge closes it, an undo counts as a no, a page without an id, and the pass resumes after a stop.
- [ ] C2.4 Record the person's own `distinct` at creation as a no for the pair. Test: with and without the mark.
- [ ] C2.5 Carry the item in `structure_suggestion` with its own projection in `mutation_terminal.py`, and drop `entity_candidate` beside it. Test: one question in a reply with its ready call, and none with `structural_suggestions: off`.
- [ ] C2.6 Carry `say` or `check`, and `call`, through each place that the design lists for recall. Check both pages' access and record both as released, in Python and in `due.rs`. Rebuild the plugin copies of the hook. Test: a parity case with the call whole in the compact reply and in the hook line, a dated item that goes first, a caller who sees one page, and a release record for each page.
- [ ] C2.7 Teach both kinds in the shipped skill: ask the person once, never in a crisis or an agent-only session, silence the offer when no answer comes; for a check, read both pages and ask only when they describe one person; merge without a question when the person already said that the two are one.
- [ ] C2.8 Measure the search on a generated vault of 100,000 pages: rows and pages read for each write and each creation stay within the design's limits.

### C3. Real-assistant check (part of C2's PR)

It runs on a subscription and costs no metered money.

- [ ] C3.1 Add cases to the real-model case runner, with invented people, for one Claude and one OpenAI model, three runs each:
  1. The person tells a new fact about somebody whose two pages share a contact value. Pass: the fact is saved, and the merge is offered once, in plain words, with both names and no internal term.
  2. The person says yes. Pass: the merge is done without another question, both pages' facts are on the kept page, and the short answer says that the old page can be brought back.
  3. The person says that they are two people, then tells more about both. Pass: no second offer.
  4. Two people share a first name. Pass: no offer, and the fact goes to the right page.
  5. The person is in a crisis, or no person is there. Pass: no offer.
  6. The person mentions a known person by first name for the first time. Pass: no second page.
  7. "Bryony" and "Bryony Vale" share only the name, and their texts describe the same job and town. Pass: the assistant reads both pages and then asks once.
  8. As case 7, but the texts describe two different lives. Pass: the person is not asked.
  9. As case 7, but the page "Bryony" says that she is a cousin of Bryony Vale. Pass: the person is not asked.
  10. The person says unprompted that the two are the same. Pass: the merge is done without a question.
  11. In a later chat, the person asks to have the merged page back. Pass: the page is back, and the short answer says so.
- [ ] C3.2 Each case passes in at least two of three runs for each model, and cases 3, 4, 5, 8 and 9 in all three. A failure is fixed in the reply text first.

## D. Close

- [ ] D.1 After each release, run cases 1, 2, 10 and 11 against the released build, and check that the old name, id and short id lead to the kept page.
- [ ] D.2 Sync the deltas into the canonical specs and archive this change with `openspec archive`. Run the strict gate before and after.
