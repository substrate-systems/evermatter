# Tasks

Requirement and scenario titles stand in quotation marks. Every test uses invented pages and files, such as a page about a person and a page about a harbour survey. Each test in group 1 must fail, for the reason that its scenario names, before the code of its part starts. The parts follow the design's order. The table "Coverage" in `design.md` says which task holds which scenario.

## 1. Failing tests

- [x] 1.1 In `tests/test_pointer_write.py`, assert the whole pointer set of "The shipped pointer set", and keep the test of a field outside the registry. In `tests/test_page_field_provenance.py`, assert that `belongs_to` is a list of page links without a writer of its own.
- [x] 1.2 Add `tests/test_belongs_to.py`. For each tool, save a picture, a PDF, a recording, a Markdown file and text. Assert the field on each file's page and the file's page in the inbound links of every named page. Assert the bytes of each named page before and after. Test two people and one job in one save, two files in one call, and two names of one page.
- [x] 1.3 In the same file, test an adopted file in each tool and `archive="members"`. Test an omitted field, an empty list, nine values and a value that is not text. For the omitted field and the empty list, compare the whole reply and page with a stored sample from before the change.
- [x] 1.4 Test "A linked file shows from both pages" in store mode and in file mode. Read the inbound links and the page with `links`. Read once before the file's page is derived. For the Markdown file, assert the name of the file's page.
- [x] 1.5 Test "A name links only the page that it names exactly". Use a part of a title, a similar name, and a nickname that the vault holds as an alias. Add a Source and an Evidence page with the title of a person's page, then remove the person's page. Give one title in link brackets, and one full path without its ending, bare and in brackets. Give a title that a current and an archived page share.
- [x] 1.6 Test "A name that links nothing never stops a save". Compare the bytes of whole replies for a missing page and a withheld page, by title, path and ref. Test a page in each append-only tree, a path with a link delimiter, two visible pages with one title, and one visible beside one hidden. Raise `PageTitlesWarming`, `PageLookupDeadline` and an unexpected error in the lookup.
- [x] 1.7 In `tests/test_save_answer_budget.py`, test the default reply of each tool for files and for text. Use eight names, one of them longer than the cut. Test a call with a new file and a repeated one, and a reply that is built again after a lost answer.
- [x] 1.8 In `tests/test_write_intake.py`, test "A save that waits resolves its names when it is written". Assert that the acceptance names no page as linked. Hide a page between the acceptance and the write. Send enough files for the shortened outcome, and lower the limit in a test of a text save for the other branch, because that outcome never holds the text.
- [x] 1.9 In `tests/test_one_step_upload.py`, test "An upload checks its names twice" for each tool, through the public save tools. Between issue and arrival, move, rename, delete and hide the named page, and give its title to a new page. Compare the answers for the deleted and the hidden page. Give the hidden page a new title first, and assert that no answer holds that title. For a Source and for Evidence, assert `linked_to` and each sentence of `not_linked` in the answer to a send in one piece. In a later status read and in the answer to a send in parts, assert the sentences and no title of a linked page. Send a picture and assert that its answer still asks for the meaning.
- [x] 1.10 In `tests/test_add.py` and `tests/test_client_artifacts.py`, test "A file that is stored already gains no link" for Sources and for Evidence. Compare the bytes of the stored page. Compare the whole reply of a restricted caller with that of a second vault without the hidden link. Send one repeat through an upload, one text with its `source_identity`, and one held Evidence file that is adopted again.
- [x] 1.11 Test "The links of a kept file last". Draw a page again in `tests/test_media_processing.py`. Move a named page, with and without a stored id, in `tests/test_pointer_write.py`. Give a Source another kind in `tests/test_reclassify_source.py`. Clear the field with a curation `edit` step and undo it in `tests/test_curation_execution.py`, and compare every other byte.
- [x] 1.12 Add `belongs_to` to the references of `PROPERTIES` in `tests/test_no_answer_confirms_a_guess.py`. Then test "A hidden page at either end of a link tells nothing" in `tests/test_belongs_to.py`. Compare whole replies with those of a second vault without the hidden page, and with those of one without the hidden file.
- [x] 1.13 In `tests/test_link_acquisition.py`, test "A link fetch says that it links no page". Assert that no lookup of a page runs, and that a known and an unknown name give equal replies.
- [x] 1.14 In `tests/test_tool_surface_contract.py`, test "The save tools ask which pages a file belongs to". Keep the tests of the sentence on linking named identities unchanged.
- [x] 1.15 In `tests/test_source_corrections.py`, test "A Source correction keeps what the Source belongs to". Cover a correction of details only, one with a new file, one with new text, one through `upload`, one whose only name has no page, and one with both. Compare the restricted caller's reply with that of a second vault without the hidden link.
- [ ] 1.16 In `native/test_page_links_parity.py`, add a page with a frontmatter link in `belongs_to`, and compare the page's links in both engines.
- [x] 1.17 In `tests/test_belongs_to.py`, test "Another save arrives while page titles load" with two callers through the dispatcher, for a file, for Evidence text and for Source text. Keep the title index loading for the whole test. Assert both saves, one sentence per title, and one wait for the index in the call, which a file save spends before it holds the write boundary.
- [x] 1.18 Test "A link that would not read back" by title and by path, for a file name with a quotation mark and one that ends in a blank. Assert the reply, the file's page and the inbound read of both pages.
- [x] 1.19 In `tests/test_one_step_upload.py`, test "Another page stands at the path of a page without a stored id" for each tool: delete two named pages without ids between issue and arrival, make one again with another title and one with the same title.
- [x] 1.20 Test "The same file with a name that has no page" for each tool, for a file and for text, and "The stored link is a path inside the managed folder" with a stored link that is such a path and one that is a bare title.
- [x] 1.21 In `tests/test_one_step_upload.py`, test "A picture without named pages" for each tool. In `tests/test_belongs_to.py`, compare the inbound read of a hidden page, by path, title and id, with that of a vault without the page (design D9, third row).
- [x] 1.22 Test "A name that is too long": assert the link of the other name, the sentence, and that no lookup runs for the long value.

## 2. Code

- [x] 2.1 Add the entry to the core `page-fields` pack, and the function that turns values into links (design D1, D2).
- [x] 2.2 Add the field to both save tools and carry it to every page writer: text, files, adoption and corrections. Refuse it with archive members (design D6).
- [x] 2.3 Write the field in the page of a Source and of an Evidence file. Keep it when a page is drawn again (design D7).
- [x] 2.4 Add `linked_to` and `not_linked` to the replies and to the shortened outcome (design D3, D4).
- [x] 2.5 Resolve the names of an upload before its ticket is issued, for each tool. Carry the refs and the words of the call to the arriving save, and its answer back to the sender (design D5).
- [x] 2.6 Compare the pages of a repeat, and bound what `kept` names (design D6).
- [x] 2.7 Add the fixed sentence to the reply of a link fetch (design D10).
- [x] 2.8 Ask for the title index once in a call, and look the names of a file save up before its boundary (design D2).

## 3. Tool texts and contracts

- [x] 3.1 Write the two texts of design D11. Measure both tools. Raise the shared limit and the two tool limits in `tests/test_tool_schema_budget.py` once, to the measured size.
- [ ] 3.2 Generate the contract files again with their own scripts: `src/evermatter/tool_surface_contract.json`, `tests/fixtures/mcp_tool_schemas.json`, `deploy/chatgpt/personal-plugin-contract.json`, `docs/capabilities.md` and the Claude server bundle. Assert that each holds the new field.

## 4. The deciding run

No prompt asks the assistant to save or to link. Every mark is read from the vault, never from the text of a chat. Each chat starts with an empty history and an invented vault. The chats use the rig's default model in Claude Code and need no metered spend. The case file and the runs are kept in the rig's run root (`EVERMATTER_OUTCOME_ROOT`), under `private-cases/belongs-to` and `runs`, and not in this repository. The case file builds its three files from invented text.

A chat counts when it kept the file. A chat without a kept file is reported on its own and drawn once more. A case with fewer than two counted chats in a mode is undecided, and the change does not go on.

- [x] 4.1 Show with one call through the connector that a file handle of the rig stores its file. Run `belongs-075344`.
- [x] 4.2 Step 1, after the first slice of the design's order and before anything else is built: the connector alone, three chats per case, 9 in all. The cases are a picture of a known person, a PDF for a known job, and a Markdown file about two people and a job. Go on when at most one counted chat of each case lacks a link to an expected page, and at least seven files are linked to every expected page. Otherwise change the tool texts and run step 1 again. Runs `belongs-075344`, `belongs-075835` and `belongs-081635`, on the first slice.
- [ ] 4.3 Step 2, on the finished version, three chats per case and mode, 21 in all. Run the three cases with the plugin. Run the two controls with the plugin and with the connector alone. The first control is a file that fits nothing known. The second is a file about a stranger who shares a first name with a known person, beside two pages with one title.
- [ ] 4.4 Judge the run. In each case, over both modes, at most one counted file lacks a link to an expected page. In each control and mode at least two files were kept, and no kept file of any case or control holds a wrong link. Report the share of files that were kept on its own.

## 5. Review and delivery

- [ ] 5.1 Get a blind review with a privacy lens. The reply to an unknown name and the new pointer decide what a caller may learn. The reviewer compares every row of the table in design D9 with a test.
- [ ] 5.2 Check that the pull request holds the user note of this change (`user-notes/saved-files-know-what-they-belong-to.md`).
- [ ] 5.3 After the release, list the tools on each connected client, and assert `belongs_to` on both save tools. On the released version with an invented vault, save one file with one name and read the inbound links of the named page.
- [ ] 5.4 Bring the deltas into the canonical specs and archive the change.
