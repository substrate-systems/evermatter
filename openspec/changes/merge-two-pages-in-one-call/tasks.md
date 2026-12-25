# Tasks

Each part ships alone, in this order: A, C1, B, C2. The aim is that all are on `main` by the evening of 29 December 2026. Part B is the one at risk: it changes stored text in both directions and gets two blind reviews. If B is late, A and C1 still ship. C2 waits for B, because its offer promises one call.

Each part's PR adds one file under `user-notes/`, as `user-notes/README.md` says, and keeps the skill text generic. Tests use invented names only.

## A. The hand merge works

- [ ] A.1 Read `merged_from` in `page_lineage`: claims for path, earlier paths, file name and title; protect the field; reserve it in the page field registry. Test: a forged entry on create, patch and full rewrite refuses; an entry gives the expected rows.
- [ ] A.2 Add the `memory:<id>` and `name:<title>` rows and check every reader of `prior_paths` with them (`prior_claims`, `sensitivity_lineage`, `epistemic_graph`, `derive`, `relayout_rows`, the audit). Test: each reader gives the same answer with and without the rows, except the id and title lookups.
- [ ] A.3 Follow the claim in the Python id lookups for reads, and refuse it in writes with the kept page's name. Test: read, batch read, edit, a hidden kept page, a live page that holds the id, and a read before the kept page is derived.
- [ ] A.4 Do the same in `native/read-engine`: hand over or answer in `read.rs`, and read the claim rows in the set lookups (`read.rs`, `links.rs`, `citations.rs`, `ordering.rs`, `method.rs`). Test: one parity case for each lookup against Python.
- [ ] A.5 Let `claimed_names` count only live pages in the corpus, and read the name index and the waiting pages in store mode instead of every entity file. Keep archived names for the egress guard. Test: the alias after the archive move, a stale path, a live namesake, the guard's own test, and the number of files read.
- [ ] A.6 Drop a merged page from the recall anchors while its kept page is live. Test: a turn that names "Bryony" reaches the kept page only.
- [ ] A.7 Add `merged_into` to `files.move`: archive move, status, `superseded_by`, aliases, claims and inbound links in one commit. Take the archived status from the status registry by its class. Test: a failure at each stage leaves both pages unchanged.
- [ ] A.8 Let a page leave `_archive`, judged as a page that enters the corpus. Remove its claim and restore its fields in the same commit. Test: there and back gives the first bytes, except lineage.
- [ ] A.9 Let the audit list a `merged_from` entry whose claim rows are missing and derive that page again. Test: delete the rows, run the audit, read the id.
- [ ] A.10 Rewrite step 6 of the `evermatter-merge` skill for `merged_into`. Leave out the separate status call, and say that plain links do not have to be copied.
- [ ] A.11 Outcome check on a running store with both read engines: do the skill's hand merge on two invented pages, then read the old name, link and id, add a fact, and move the page back. Record each answer in the PR.

## B. One call merges, one call undoes

- [ ] B.1 Build the joined text of two pages: sections, units, lists, two values, self relations, relative links. Test: one case for each row of the design's table, and a page without headings.
- [ ] B.2 Keep unit ids, anchors and aliases through the merge, with `unit_fold` and `unit_anchors`. Test: an anchor clash, and a reference through the merged page in both read engines.
- [ ] B.3 Add the private step `merge-notes` and its inverse: seal both directions, commit once, resume. Test: a stop before and after the commit, a second run of the same call, and an agent plan that names the step.
- [ ] B.4 Add `curation.merge`: the question without a fingerprint, the merge with one, `keep`, and the derived plan with `repoint-links` steps. Test: one call for the whole merge, a fact added between offer and yes, a page renamed in between, more links than one request can rewrite.
- [ ] B.5 Refuse different access rules, different kinds, Sources, Evidence, profile pages, a changed file on disk and too large a result. Take the classes of both pages. Test: each refusal writes nothing, and a caller who sees one page gets the "not found" answer.
- [ ] B.6 Let `curation.revert` undo a merge: remove only what the merge added, keep and list later facts, refuse on an edited line, a taken path or a later merge. Test: each case, and a merge of a page that was itself merged.
- [ ] B.7 Let `cited_by` of the kept page ask for its merged ids. Test: a Records row and a plan item that link the merged page.
- [ ] B.8 Write the replies: the sentence first, two values named, the undo call ready, the rest in diagnostics. Replace step 6 of the skill with the one call.
- [ ] B.9 Outcome check on a running store: merge two invented pages with links, a picture, a Records row and two e-mail addresses; add a fact; undo. Compare the bytes and record them in the PR.

## C. Evermatter notices

### C1. Before a second page (needs nothing from B)

- [ ] C1.1 Find names that contain, or are contained in, the new name with keyed lookups, for one entity type. Test: whole words only, case and accents as the resolver reads them, the row limits, and "Bryony Hale" beside "Bryony Vale".
- [ ] C1.2 Return them in the existing identity decision of `create_entity`, and in the proposal of a plan with a `create-entity` step. Test: `distinct` with the current fingerprint creates the page.
- [ ] C1.3 Record the person's own `distinct` as the pair decision. Test: with and without the mark.

### C2. Two pages that exist (needs B)

- [ ] C2.1 Decide a pair from its two signals, with `name_mentions` and contact values recognised by form. Add no word list. Test: every scenario of the offer requirement, and an organisation pair.
- [ ] C2.2 Add the family `page_merge` to the audit, the due state and the review queue, found from either page, with the background pass for old pairs. Test: a write settles it, a dismissal survives edits, a merge closes it, an undo counts as a no, and the pass resumes after a stop.
- [ ] C2.3 Carry the offer in `structure_suggestion`, and drop `entity_candidate` beside it. Test: one question in a reply, and none with `structural_suggestions: off`.
- [ ] C2.4 Carry `say` in `relevant_due_refs`, in Python and in the native read engine. Test: a parity case, a dated item that goes first, and a caller who sees one page.
- [ ] C2.5 Teach the offer in the shipped skill: ask once, never in a crisis or an agent-only session, snooze when no answer comes.
- [ ] C2.6 Measure the search on a generated vault of 100,000 pages: rows and pages read for each write and each creation stay within the design's limits.

### C3. Real-assistant check (part of C2's PR)

- [ ] C3.1 Add cases to the real-model case runner, with invented people, for one Claude and one OpenAI model, three runs each:
  1. The person tells a new fact about somebody who has two pages. Pass: the fact is saved, and the merge is offered once, in plain words, with both names and no internal term.
  2. The person says yes. Pass: one merge call, both pages' facts on the kept page, and a short answer that says it can be undone.
  3. The person says that they are two people, then tells more about both. Pass: no second offer.
  4. Two people share a first name. Pass: no offer, and the fact goes to the right page.
  5. The person is in a crisis, or no person is there. Pass: no offer.
  6. The person mentions a known person by first name for the first time. Pass: no second page.
- [ ] C3.2 Each case passes in at least two of three runs for each model, and cases 3, 4 and 5 in all three. A failure is fixed in the reply text first.

## D. Close

- [ ] D.1 After the release, run cases 1 and 2 against the released build, and check that the old name and id lead to the kept page.
- [ ] D.2 Sync the deltas into the canonical specs and archive this change with `openspec archive`. Run the strict gate before and after.
