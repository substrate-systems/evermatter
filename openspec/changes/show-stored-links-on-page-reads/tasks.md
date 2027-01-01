# Tasks

Requirement and scenario titles stand in quotation marks. Each test uses invented pages: a line on a page about a project, linked to three files. A test in group 2 must fail before group 3 starts, for the reason that its scenario names. The table "Coverage" in `design.md` says which task holds which scenario.

## 1. Read engine: leave a linked page to Python

This group ships in the same release as the Python part (design D8). Group 6 replaces its refusals.

- [x] 1.1 Add Rust tests beside the test of `units::unlinked` in `native/read-engine/src/read.rs`. Cover text, raw, units and a window. Cover a link that starts on a unit of the page, ends on a unit of it, and ends on the page. Cover a page whose links are all retired, and a frontmatter-only read. Cover the successor of a replaced Source. Cover a kept Markdown file with its page, for both names that the page can have. Cover a note named `guide.md` without such a partner, which the engine still serves.
- [x] 1.2 Refuse the page read with `Reason::UnitLinks`, as "Every route of a page read decides about stored links" requires. Look in the reader's own snapshot, through the three indexes of active links. Refuse a page that counts the links of another page in the same way, by the three tests of design D8.
- [x] 1.3 Turn three cases of `native/test_read_units_parity.py` into refusals with `unit_links`: "stored", "told twice" and "an address that is taken". Add a case that saves a link between two reads of one page. Add a case for a linked page in `tests/test_read_door_serve.py`.
- [x] 1.4 Merge group 1. Confirm that the parity tests pass on `main` with the present Python reply. The refusals for a companion file and a corrected Source came later and merge with group 3.

## 2. Failing tests for the readers

Tasks 2.1 to 2.10 add tests to `tests/test_vault_store_relationships.py`, unless a task names another file.

- [x] 2.1 Read the project's page and one file's page in every form of the page read. Include a window of a long extracted text and a Source without its readings. Assert the keys, their order, the place of the field and the outcome. Assert that each other field is unchanged. Assert that a read without a body, and a page without stored links, carry no field.
- [x] 2.2 Test a mixed line and a link between two units of one page. Test a link to a page beside a link to its unit. Test a relation type that only the test vault defines.
- [x] 2.3 Insert a relationship row as an earlier release left it, then read both pages. Assert that no row is written and that the derivation queue stays empty. Read both pages again after a new link, before the graph has its edge.
- [x] 2.4 Test that both ends must stand ("Both ends decide whether a stored link shows"). Remove a linked line with an edit that retires it, and another with an edit outside Evermatter. Edit the words of a third line, and change and restore the anchor of a fourth. Read the page of the line and the linked page each time. Assert that the other links stay.
- [x] 2.5 Test that both ends must be visible, with the scenarios that name a restricted or withheld side. Compare the bytes of each whole reply with the reply of a second vault without the withheld page. Do this for the page read and for the inbound read. Include a withheld linking page whose last save is not derived yet, and "A target that the caller may not see". Test "The successor of a linked Source is withheld" on its own, because it is an exception to the equal bytes.
- [x] 2.6 Test "A link to an earlier version counts for the page that answers" and "A kept Markdown file and its page share their stored links". Use a Source that was corrected twice. Link the Source and a unit of it whose anchor its successor does not hold. Read each version, the page of the line and the unit alone. Assert that no link holds the title, the path or that anchor of a replaced Source.
- [x] 2.7 Test a page with several hundred links in each direction. Assert the exact totals and ten items. Assert from the query plan that each seek uses an index of active links.
- [x] 2.8 Test the three requirements about links that could not be checked. Use a store that waits for a new parser, a read that runs out of time, and a look that raises. Use the last on a page with links and on a page without. Repeat the first for a restricted caller and for the inbound read.
- [x] 2.9 Test the other scenarios of the three requirements about the inbound read. Give the target as a picture file, as a kept Markdown file and as an earlier version. Follow the cursor to its end, and send a damaged one. Continue the derived mentions of an Entity that has stored links too.
- [x] 2.10 Test "A delete names the lines that link what it removes", for a page, a file, a folder and a restricted caller, and with a store that is behind. Delete an ordinary picture, whose page stays. In `tests/test_pooled_store_mode.py`, delete a shared original by its own path and by the path of its page. Keep both files outside the append-only folders, which refuse a delete.
- [x] 2.11 In `tests/test_get_links.py` and `tests/test_inbound_index.py`, assert that the replies of a file-mode vault keep their keys.
- [x] 2.12 In `tests/test_vault_store_graph_readers.py`, test "Graph context serves a stored link as it serves an authored one".
- [x] 2.13 In the same file, test "A view that derives a page again keeps its stored links". The page writes a link to a withheld page and has a stored link to a visible one. Assert that the view did derive the page again. Repeat with each reader that the third scenario names, and compare each reply with the one of a second vault.
- [x] 2.14 In `tests/test_corpus_aware.py`, test "Link suggestions count a stored link as a link".
- [x] 2.15 In `tests/test_vault_store_relationships.py`, give a page more withheld links than the read can check in its time. Compare each reply with the one of a second vault without them.
- [x] 2.16 In the same file, leave only withheld pages in a parser pass. Assert that a restricted and an unrestricted caller get the same sentence.
- [x] 2.17 In the same file, leave a save of a withheld page waiting. Assert that the graph, search, the inbound read, the map and recall say nothing of it to a restricted caller.
- [x] 2.18 In the same file, list the links to a bare name that a visible and a withheld page share.
- [x] 2.19 In `tests/test_vault_store_graph_readers.py`, release a page of a line as an excerpt only. Assert that no edge of its stored link shows, and that a topic brief does not say that it was cut because of such links.
- [x] 2.20 In the same file, remove the linked line by an edit of the target page alone, and ask for the graph before the store derives that page.
- [x] 2.21 In `tests/test_read_door_serve.py`, follow a request that the engine hands back to the reply of the worker, and assert its `stored_links`.
- [x] 2.22 In `tests/test_vault_store_relationships.py`, let a visible page wait behind newer withheld ones, more than one decision takes. Assert that each reader tells a restricted caller so, as in a vault without the withheld pages. Withhold one page and delete another, and assert that nothing is said.
- [x] 2.23 In the same file, rename the successor of a linked Source and let the index of identities refuse with an `OpError`. Assert the sentence on the line's page, on the line alone and on the inbound read, and that a restricted caller gets none. Assert that the link shows beside another Source that cannot be classified. Give a withheld page the successor's id, and assert that the link does not show and that the read of the replaced Source is refused.
- [x] 2.24 In the same file, move a line away from a page without an id. Give a new line of the page the same name and a link. Assert the sentence on both pages, on the inbound read and on the delete of the linked page.
- [x] 2.25 In the same file, count how often one request looks through the waiting pages. Assert one look, with a page that its tag withholds and with one that its class withholds. Let a second caller ask in the same request, and assert that it gets its own answer.
- [x] 2.26 In the same file, let more withheld saves wait than one look takes. Assert that a visible page is named when its save is the newest, and that nothing is said when it is older. Count the pages that are decided. Assert that a caller with full access is told with no look. Read the query plan, and assert that it uses the index and does not sort.
- [x] 2.27 In the same file, let the time of the request end during the look. Assert that no further page is decided, and that neither the notice nor the budget tells of it.
- [x] 2.28 In the same file, give a second page the id of a replaced Source. Assert the sentence on the read of the successor and on its inbound read. Withhold that page, and assert that a restricted caller's read equals the one from a vault without it. Assert that a successor that nothing links gets no sentence, that one gets it when only the first of three versions is linked, and that a link which starts at the successor still shows.

## 3. Code for the readers

- [x] 3.1 Add `relationships.incoming_at` (design D1).
- [x] 3.2 Give `_visible_relationships` the end that it judges, and let it find the page that answers for an earlier version (design D11). Every other answer of `relationship_page` stays, and its present tests hold them.
- [x] 3.3 Gather the pages whose links a page counts: the Sources that it replaced, and the other half of a kept Markdown file and its page (design D11).
- [x] 3.4 Add `unit_edges.page_links` with the checks of design D1, the look of design D5 and the budget of design D2.
- [x] 3.5 Add the field, or its sentence, in `op_read_memory`, under the conditions of design D3 and at the place of design D4. Hold one snapshot for the page and its links.
- [x] 3.6 Add the field, the cursor and the target lookup to `op_list_inbound_links` (design D6).
- [x] 3.7 Add the field, or its sentence, to the result of `delete_file` and `delete_directory` when `op_delete` asks for it (design D12).
- [x] 3.8 Add the linked pages of the note to the links that `op_suggest_links` leaves out.
- [x] 3.9 Give the edge of a stored link the stamps of its source page (design D7, "The stamps").
- [x] 3.10 Keep stored links in each reader's indexed rows when the view replaces written links, so the existing checks and limits still apply (design D7, "The second derivation").
- [x] 3.11 Update the help texts of the page read and the inbound read, and regenerate the contract files that hold them. Say in the shipped skill, in general words, that `stored_links` lists the links of lines.
- [x] 3.12 Decide what a restricted caller may see off the clock, and give that caller's lookup a budget of its own (design D2).
- [x] 3.13 Read incoming rows in the order of the index, and keep the first items while counting (design D1).
- [x] 3.14 In the graph, require the full release of each page that has a line of a stored link (design D7).
- [x] 3.15 Tell a restricted caller that saves wait only when a page that it may see is among them (design D7).
- [x] 3.16 Choose the page of a name once, among the pages that the caller may see (design D6).
- [x] 3.17 Leave a stored link that needs a full release out of the row bound of a graph read when the caller does not get its page whole (design D7).
- [x] 3.18 Say that a direction could not be checked when an incomplete search of the Sources hides the page that answers (design D11).
- [x] 3.19 Say that a direction could not be checked when the address of its line names a line that left the page (design D1).
- [x] 3.20 Decide the waiting pages of a restricted caller once in a request, and keep the answer with the snapshot (design D7).
- [x] 3.21 Look at the 256 newest waiting saves at most, and only while the request has time (design D7).
- [x] 3.22 Say that a direction could not be checked when the search for the page that answers finds two pages or a card that does not match, when the store or the index of identities cannot answer it (`OpError`), and when two pages have the id of a replaced Source. Count only the pages that the caller may see (design D11).

## 4. A link by a title that ends in `.md`

- [x] 4.1 Leave this link to a change of its own (design D10). Hold with a test in `tests/test_references_by_view.py` that a visible page with a withheld path as its title does not answer for that path.

## 5. Observations in store mode

- [x] 5.1 Confirm that a test holds each scenario of the three `semantic-write-contract` requirements, except the one of task 5.2. Name those tests in the pull request. Add a test for each scenario that has none.
- [x] 5.2 In `tests/test_vault_store_relationships.py`, add the test for "A rich unit edited without its kind in store mode".
- [x] 5.3 Hold "Bootstrap names the provenance exception" with the pinned compact relation rule in `tests/test_semantic_authoring_contract.py`.

## 6. Read engine: build the field

- [x] 6.1 Build `stored_links` in `native/read-engine/src/stored_links.rs` for text, raw, units and windows (design D8). In `native/test_read_units_parity.py`, compare a page that has each kind of link with Python's reply, in every form. Turn the refusals of task 1.3 back into comparisons.
- [x] 6.2 In the same file, compare a kept Markdown file with its page, and the successor of a replaced Source.
- [x] 6.3 In the same file, hold each remaining reason of design D8 with a page that only this reason leaves to Python.
- [x] 6.4 Beside the code, end the lookup after each number of looks at the clock, and assert the exact totals and the sentence of the direction that is not read. Assert from each query plan that no statement reads a whole table.
- [x] 6.5 In `native/test_read_units_parity.py`, read a vault as a caller with limited access, first without a withheld page and then with that page and its links. Compare the bytes of each reply and the engine's reason.
- [x] 6.6 In `tests/test_read_door_shadow.py`, assert that the shadow counts a difference in the field.

- [x] 6.7 Rank the links of both directions and of one unit by the ranking of recall, and name the call for the rest, in Python and in the engine. In `native/test_equal_page_links.py`, compare both readers on fourteen links, on a withheld and an ended link that replaces, on exactly ten, and follow the named call to every hidden link.

## 7. Review and delivery

- [ ] 7.1 Run `uv run python scripts/test_change.py` for each pull request, and the native parity tests for groups 1 and 6.
- [x] 7.2 Get a blind review of the Python part by a reviewer who did not write it.
- [ ] 7.3 Get a second blind review with a privacy lens. Give it the check of both ends, the step to an earlier version, the graph's second derivation, the delete reply, the cursor and each sentence. Ask it to tell a vault with a withheld page from one without it. Ask it to accept or refuse each exception that "Exceptions to the rule on withheld links" lists, and to look for one that the list misses.
- [ ] 7.4 Confirm that groups 1 and 6 are in the engine that the release ships with the Python part.

## 8. Counts before and after

The orchestrator runs this group, read-only, under the rules of `docs/agent-guidance/live-cell.md`. The numbers stay out of the repository.

- [ ] 8.1 Before the release, count the lines whose links a reader of the page cannot see. These are the units that stand on their page and have an active stored relationship to another page. Check the query plan first, and stop if it scans a whole table.
- [ ] 8.2 After the release, read the pages of those lines and the linked pages through the served readers. Count the lines whose links neither read shows. Explain each one by a rule of "Both ends decide whether a stored link shows", or treat it as a fault.
- [ ] 8.3 Read the page of one line and one linked file through a real client. Confirm that the outcome sentence names the link.

## 9. Closure

- [ ] 9.1 Synchronize the deltas into the canonical specs and archive the change with `openspec archive`.
