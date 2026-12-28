# Design

The spec deltas state what each save and each read does. This file says how, why and in which order, and it names requirements by title. Line numbers are those of the commit that this change starts from. A name marked "to be built" does not exist yet.

## Context

A saved file gets a page of its own: a Source page, or a page beside an Evidence file. Today this holds for that page:

- No field of either save tool says whom or what the file is about.
- An assistant can link the file afterwards, with a write to the page of the person or work. That is a second call to another tool.
- The page can already hold links in declared pointer fields. `discussion` and `transcripts` are two of them.
- The inbound read counts such a frontmatter link as it counts a link in a text.

So the missing part is a field in the save, not a new kind of link.

## Goals and non-goals

**Goals:** the outcomes of the requirements in the three spec deltas.

**Non-goals.** These keep their present behaviour:

- the graph. `belongs_to` binds no relation, so `graph_context` does not show it;
- files that were stored before this change, and files that arrive through `upload_files`;
- a row in Records. A row is not a page, so `belongs_to` cannot name one;
- `cited_by` on a page read, and `cited_by_count` on search hits (D8);
- a client that cannot pass a file to a tool. Nothing here gives it a way to send one;
- the hook that reminds an assistant of a shown picture, and the shipped skill. Their texts stay as they are.

## Decisions

### D1. The link stands on the file's page, in a pointer field

`belongs_to` becomes an entry of the core `page-fields` pack (to be built): `role: pointer`, `carries: page-link`, `shape: list`, and no `writer`. Both page writers put the list in the frontmatter that they already compose, so the page and its links are one write.

A link on the person's page would need a second write to a page that somebody may be editing. It would also grow that page with each file.

Every reader of pointer fields takes its list from the registry. A move, a curation step and the release boundary therefore treat `belongs_to` without a branch of their own. Python code names the field only where it writes, keeps or reports it.

The link has the form that `transcript_links.link_to` writes: the full path in link brackets, without the file ending.

### D2. One function turns a value into a link

One function (to be built) serves both tools. For each value it takes off the link brackets, because the lookup does not. Then it calls `page_names.resolve_page` with `prefer_editable`. That lookup is exact and reads no aliases. It follows refs, ids, paths and titles, and drops the matches that the caller may not see. The lookup gives a path without its file ending back as it came, and link brackets hold such a path. The function therefore adds the ending when a page stands there. It gives an unknown value back in the same way, so the function then checks that the page exists. It refuses four kinds of answer, all in the same words:

- no page, or a ref that the lookup refuses;
- a page that the caller may not read in full (`duplicates.withheld`);
- a page in an append-only tree (`vault.in_append_only_tree`);
- a path whose written link does not read back as that page (`transcript_links.reads_back`, to be built). The check writes the link as the page writer does and reads it as the inbound read does. It refuses a character that link brackets cannot hold (`WIKILINK_DELIMITERS`), a quotation mark and a blank at the end of the name.

The last refusal is what keeps `linked_to` true: it never names a page whose link no read would show.

`WIKILINK_DELIMITERS` in `transcript_links.py` is the one set of such characters. The answer to an uploaded picture held a second copy with one more character, the mark of a block reference. That character joins the shared set, and the copy goes.

A value of more than 1024 characters, the bound of a page path, is not looked up. Its sentence says that it is too long to name a page, and the save goes on like after any other value that links nothing.

`prefer_editable` is what keeps a saved file from taking a title from a person's page. The third refusal covers the case where only the saved file has the title.

When a current page and an archived or replaced one share a title, the lookup gives the current page. An ambiguous title raises `AmbiguousTitle`, which already lists only candidates that the caller may see. A title that cannot be checked yet raises `PageTitlesWarming` or `PageLookupDeadline`. The function turns each into its own sentence. No unexpected error of the lookup may stop the save either. It counts as "could not be checked".

**A call waits for the page titles at most once.** Titles are read in an index that loads after a start and after some writes. A lookup under a request budget waits a few seconds for that load (`_TITLES_BUILD_WAIT_SECONDS`), and every other save waits for the one that holds the write boundary. A wait per name inside the hold could therefore refuse a second caller's save. Two rules prevent it:

- The function asks for the index once in a call (`page_names.title_index`, to be built). All titles of the call share the answer. When the index still loads after that one wait, each title gets the same sentence without another wait. Paths and ids need no index and still resolve.
- A file save looks its names up before it takes the boundary, so its one wait keeps nobody waiting. Inside the boundary it checks again that each page still exists and that the caller may read it (`Resolution.rechecked`, to be built). That check reads the page's own state and no index.

A text save holds the boundary for its whole command, because the dispatcher takes it for every command of that kind. Its one wait therefore lies inside the hold, as does that of a file save when the server runs with the wide boundary. One wait is shorter than the time that a second save waits for the boundary before it is refused.

Never waiting inside the hold was tried and rejected. The index is often not current for a moment after a write, and its load ends within the wait in a small vault. Without the wait, a text save right after a start or another write linked no title at all. Moving the lookup of a text save before its boundary would need a change to the dispatcher, outside this change.

A call without a request budget, such as the command line, builds the index itself, as every write there does today. This stays.

### D3. Two reply keys, not warnings

`linked_to` and `not_linked` (both to be built) stand at the top level of the reply, beside `cite_as`. Warnings are the wrong place for three reasons in `mutation_terminal`:

- a warning is cut at a fixed length;
- a reply holds at most eight of them;
- warnings of the whole call are dropped when the reply has file rows.

Each new key needs one line in the projection that already keeps `cite_as`. A sentence of `not_linked` cuts a long value and keeps the rest of the sentence whole.

After a finished save, the sentence says which link to put in a line of the page that the file belongs to. It names the file's page and not the file, because a Markdown file kept as proof has a page with another name.

### D4. A save that waits

The queue keeps the arguments of the call and runs the same command later as the sender. The names are resolved there, so nothing is stored about a page that the sender could see earlier. An acceptance says nothing about links, because nobody knows the result yet.

The settled outcome keeps the whole reply up to a size limit. Above it, one of two branches of `_bounded_outcome` cuts it. For files, `compact_source_outcome` keeps a few keys. For every other save, the branch keeps no list at all. Both gain the two new keys. A login that may not read stored details gets neither, through the check that exists (`_stored_details_admitted`).

### D5. An upload: resolve at issue, judge at arrival

This is the rule of "An upload checks its names twice", and the code that carries it.

1. **At issue,** both upload branches (`op_capture_source` and `op_preserve_artifacts`) resolve the values before they build the arguments that the ticket holds. The ticket keeps the ref of each page, or its path when the page stores no id. Beside each it keeps the words of the call, and beside a path also the title that the page had then (to be built).
2. **At arrival,** the save command runs with these refs, as the ticket's caller. The function of D2 judges each again.

| Between issue and arrival, the page | The arriving save |
|---|---|
| moved or got a new title | links it at its new place, because a ref follows its page |
| moved, and stores no id | links nothing. A write never follows an earlier path |
| was deleted or withheld | links nothing, in the words for a missing page |
| stores no id, was deleted, and another page now stands at its path | links nothing, in the words for a missing page, when the page there has another title |
| stores no id and got a new title at its path | links nothing, in the same words. The save cannot tell it from the row above |
| was merged into another page | links the page that its ref names then. This change adds no rule for it |
| lost its title to a new page | does not link the new page, because the title is not looked up again |

A page without a stored id has nothing that follows it, so the title is what the arrival compares, apart from case and outer spaces (`vault.title_key`). One limit remains: a page that is deleted and made again at the same path with the same title is linked. It has the name and the place that the caller chose, and nothing stored could tell the two apart. Comparing the content instead was rejected, because an edit of the page before the file arrives would then lose the link.

Three places would lose the field without an error. `_save_on_arrival` copies a fixed set of keys from the ticket. For Evidence and, in `_save_source_on_arrival`, for a Source, the arrival takes only the first file row of the reply. All three must carry the new keys. `_saved_answer` then puts each sentence of `not_linked` among the steps in `next`.

A value that links nothing at issue leaves the ticket. The caller has read its sentence, so the send does not repeat it.

**The stored receipt holds `not_linked` and never `linked_to`.** The arrival stores its receipt, and two later reads give it after a check of the file's own page alone (`visible_saved_receipt`): the status read, and the answer to an upload that is sent in parts. A title in it could name a page that was hidden since. A sentence of `not_linked` repeats the words of the call and is the same for a missing and a hidden page, so it tells the sender nothing new. An upload in one piece answers from the reply of the save itself, so that answer holds both keys. The file's page shows its links as far as the reader may see them.

**The picture's next step keeps its words.** The answer to an uploaded picture asks for what the picture means, on the pages of the people and work, with a link to the picture. That link says where the line on those pages comes from. `belongs_to` does not say what the picture means, so it does not replace the step.

**Every uploaded picture gets that step.** Before this change the answer read the picture's page from the key `page`, which only a Source receipt holds. An Evidence receipt names its page in `sidecar_path`, so a picture kept as Evidence got no step. `_saved_answer` now reads either key. This changes the answer to an Evidence picture also when the call has no `belongs_to`, and the proposal names it as the one exception to "answers as before".

### D6. Repeats, corrections, adoption and archives

- **Repeat.** `_fields_not_applied` and `evidence_reuse.fields_left_out` compare the pages, not the words of the call. They list `belongs_to` only for a page that the stored file does not link. Two repeats return before that comparison today: text with a `source_identity` that is stored already (`add`), and an adopted Evidence file (`_replayed_evidence`), which compares the file name and the sensitivity alone. Both gain the comparison. `kept` leaves out each page that the caller may not read in full. When the only difference is a hidden link, the reply is silent. A stored link is read as the path it holds, in the vault or inside the managed folder, and never as a title: a visible page with that title must not stand in for it. When `kept` can name no page, it says "no page that this reply can name" and not "none". Those words are true for an empty field, for a hidden page and for a link that names no page by its path, and they are the same in all three cases.
- **A repeat with a name that links nothing.** The stored page takes no link, and the comparison above lists only pages. So the reply of a repeat holds the sentences of `not_linked` too, with the stored page as the one to link later, and never `linked_to`.
- **Correction.** `correction_carry` gains the field. A correction that names pages and links none of them carries the old links, so that one misspelt name does not clear them. For a correction through `upload`, the links are carried when the file arrives and never stand in the ticket. When no value of such a call names a page at issue, the ticket leaves the field out, because an empty list would clear the old links. The carried links are copied as they stand and are not resolved again. A link that the caller may not see is therefore neither lost nor reported. A replaced Source stays out of the inbound read, as `source_corrections.silence` decides today.
- **Adoption.** `_capture_source_adoption` passes the source fields through. `_preserve_evidence_adoption` has fixed parameters and gains one.
- **Archive members.** `archive="members"` stores no page for the archive itself. The call refuses `belongs_to` there, as it refuses a title.
- **Image views.** `belongs_to` stays out of `source_imports.derivative_key`, so naming another page does not make a second view of one image.

### D7. The life of a link

A drawn page is composed anew from the file. `transcript_links.with_kept_links` keeps the links of recordings through that, and it must keep `belongs_to` too. This is the one place where the registry entry alone does not carry the field.

A move rewrites pointer fields through the governed pointer write, also on append-only pages. A wrong link is taken back with a curation `edit` step, or with a correction of the Source. Both exist.

One limit exists today and stays. A move leaves the old link in place when the new name would tell the readers of the file's page something hidden.

### D8. The citation count of a page read stays as it is

`cited_by` counts rows in Records and items in plans. It counts no link in a text and no pointer in a frontmatter, so a person's page that only files link reads "count 0" there. The page's links are in the option `links` and in the inbound read, and both show the file.

Two ways to say this in `cited_by` were rejected here. Counting files changes what a citation is: it names a row and a field, and the cursor, the search hits and the read engine depend on that form. A fixed sentence beside an empty count would stand on many page reads that no file concerns, and the read engine would have to change with it. The count misses links in a text today as well, so this belongs in a change of its own.

### D9. What a restricted caller learns, path by path

The requirement is "A hidden page at either end of a link tells nothing". These are the paths:

| Path | What the caller learns | Code |
|---|---|---|
| The file's page, as text, raw or with `links` | That the page has a reference without an answer. The mark is the same for a hidden page and for one that never existed | `_strip_page_provenance`, `_strip_unanswered_provenance` |
| The inbound read of a visible page | Nothing about a hidden file. A quoted line of a visible file has the same mark for a hidden neighbour | `op_list_inbound_links`, `_marked_fields` |
| The inbound read of a hidden page | The answer for a missing page | `op_list_inbound_links` |
| A page read of the person's page | `links` leaves out hidden files. | `link_summary` |
| The reply of a save | One wording for missing, hidden and unlinkable. An ambiguous title lists visible candidates only | the function of D2 |
| The answer to an upload | For a page that is gone or hidden, the words of the call, and never a title that the page got later | D5 |
| The reply of a repeat | Only the caller's own pages and links that the caller may see | D6 |
| The outcome of a waiting save, read later | Nothing, unless the login passes the check at that time | `_stored_details_admitted` |
| The status of an upload, and the answer to an upload in parts | The words of the call. The stored receipt never holds a title. An upload in parts stores its receipt in its session too (`upload_sessions.py` 1412) | `_record_send_outcome`, `visible_saved_receipt` |

The first row is weaker than "the reader sees no link". The reader sees that a reference stands there, as for every pointer field today. Hiding the mark for this field alone would itself tell the two cases apart.

A restricted caller sees a new link from the other side only after the file's page is derived. That is so for every link today.

### D10. A link fetch

A call with only a title and an address starts a fetch, and its page is written later by another path that takes fixed fields. Refusing `belongs_to` there would cost one more call and could lose the source. Carrying the links through the fetch would need a stored request and a second look at the caller's rights. So the fetch goes on, and the reply says that nothing was linked.

### D11. The tool texts

The description of `belongs_to` (to be built):

> Pages this file belongs to, such as the person or job it is about: titles or ids from recall_context or search_memory. Counts for every file in the call. Leave out what has no page; never guess.

The keep-unasked sentence of `save_source` gains "and name its people and work in belongs_to". Each connected client sees these texts at every engagement level, with or without a plugin. Whether an assistant keeps a file unasked still follows the existing sentence about proactive capture.

`LINK_NAMED_IDENTITIES_GUIDANCE` stays word for word. The builder measures the two tools and raises `TOTAL_BUDGET` and the two tool limits once, to the measured size.

## Risks

- **Assistants leave the field out.** Nobody has shown yet that they fill it. The first step of the deciding run tests this before the release, and the tool texts change first when it fails.
- **A wrong link.** An exact title can still belong to the wrong person. The controls of the deciding run allow no wrong link. A curation step takes one back.
- **A title is misspelt.** The file is kept without the link, and the reply says so. An assistant may not act on that reply.
- **An older version reads a page with `belongs_to`.** The file and its page stay readable. A curation `edit` step cannot change the field there, because that version does not know it as a pointer.

## Order

1. **The first slice:** the registry entry, the function of D2, both page writers for files and text, the two reply keys and the tool texts.
2. **The first nine chats** on that slice (task 4.2). They answer the open question of this change: does an assistant fill the field unasked? Nothing else is built before they pass.
3. The waiting save, the upload, the repeat, the correction and the adoption.
4. The size limit and the generated contract files, then the rest of the deciding run and the release.

All parts ship in one release. To undo the change, revert it. Pages keep their `belongs_to` lines, which remain valid links.

## Coverage

A is the `attachment-source-ingestion` delta, D is `durable-source-capture` and P is `page-field-registry`.

| Requirement | Scenario | Task |
|---|---|---|
| A: A save names the pages that its files belong to | A picture of a known person | 1.2 |
| | Each kind of file through each tool | 1.2 |
| | Several files and several pages | 1.2 |
| | Two names for one page | 1.2 |
| | A held file is adopted | 1.3 |
| | An archive is kept as its members | 1.3 |
| | A save without the field | 1.3 |
| | A list that is no list of up to eight names | 1.3 |
| A: A linked file shows from both pages | The person's page is asked for its links | 1.2, 1.4 |
| | A Markdown file kept as proof | 1.4 |
| | A file that was saved a moment ago | 1.4 |
| A: A name links only the page that it names exactly | A stranger with a known first name | 1.5, 4.3 |
| | A saved file has the title of a person's page | 1.5 |
| | Only a saved file has the title | 1.5 |
| | A title as a page shows it | 1.5 |
| | A path as a link shows it | 1.5 |
| | A current and an archived page share a title | 1.5 |
| A: A name that links nothing never stops a save | One name of three has no page | 1.6 |
| | A hidden page answers as a missing one | 1.6 |
| | A page that takes no link | 1.6 |
| | A link that would not read back | 1.18 |
| | Two pages have one title | 1.6, 4.3 |
| | One of two pages with one title is hidden | 1.6 |
| | Page titles are not ready | 1.6 |
| | A name that is too long | 1.22 |
| | Another save arrives while page titles load | 1.17 |
| A: The reply of a save names the pages it linked | Files and text through both tools | 1.7 |
| | A file and a repeat in one call | 1.7 |
| | The reply was lost | 1.7 |
| A: A save that waits resolves its names when it is written | A busy vault | 1.8 |
| | The named page is hidden before the write | 1.8 |
| | A long outcome | 1.8 |
| A: An upload checks its names twice | A wrong name in the first call | 1.9 |
| | The file arrives | 1.9 |
| | The named page moves before the file arrives | 1.9 |
| | The named page is gone or hidden before the file arrives | 1.9 |
| | Another page takes the title before the file arrives | 1.9 |
| | A picture's meaning is still asked for | 1.9 |
| | A picture without named pages | 1.21 |
| | The status of an upload is read later | 1.9 |
| | A large file is sent in parts | 1.9 |
| | A page without a stored id moves | 1.9 |
| | Another page stands at the path of a page without a stored id | 1.19 |
| A: A file that is stored already gains no link | The same file for another person | 1.10 |
| | The same file for the same person | 1.10 |
| | The same file with a name that has no page | 1.20 |
| | The stored link is a path inside the managed folder | 1.20 |
| | The stored page links a hidden page | 1.10 |
| | The same text under one identity | 1.10 |
| | The same held file is adopted again | 1.10 |
| | The same file through an upload | 1.10 |
| A: The links of a kept file last | The page of a file is drawn again | 1.11 |
| | A named page moves | 1.11 |
| | The file's page gets another kind | 1.11 |
| | A wrong link is taken back | 1.11 |
| A: A hidden page at either end of a link tells nothing | The reader may see the file and not the person | 1.12 |
| | The reader may see the person and not the file | 1.12 |
| | One file belongs to a visible and a hidden page | 1.12 |
| | A restricted login reads the outcome of a waiting save | 1.12 |
| A: A link fetch says that it links no page | A fetch with a named page | 1.13 |
| | A fetch with an unknown name | 1.13 |
| A: The save tools ask which pages a file belongs to | A client that sees only the tools | 1.14, 4.2 |
| | The tools that write notes | 1.14 |
| P: Pointer fields are registry data | The shipped pointer set | 1.1 |
| | A field outside the registry stays fixed | 1.1 |
| D: A Source correction keeps what the Source belongs to | A correction omits the pages | 1.15 |
| | A correction changes the pages | 1.15 |
| | A correction names an unknown page | 1.15 |
| | A correction names only an unknown page | 1.15 |
| | A correction arrives as an upload | 1.15 |
| | A carried link that the caller may not see | 1.15 |

## Existing names

Each name was read at its line. Files without a folder are in `src/evermatter/`.

| Name | File and line | What it does |
|---|---|---|
| `SaveSource`, `SaveEvidence` | `public_tools.py` 926, 991 | Declare the arguments of the two save tools |
| `_save_source`, `_save_evidence` | `public_tools.py` 960, 1013 | Turn a call into the internal command |
| Texts of `save_source`, `save_evidence` | `public_tools.py` 1669, 1683 | Tell a client when to use each tool |
| `LINK_NAMED_IDENTITIES_GUIDANCE` | `semantic_authoring.py` 662 | The sentence on linking named identities |
| `op_capture_source` | `commands.py` 10928 | Saves Sources, fetches links and issues upload tickets |
| `op_preserve_evidence`, `op_preserve_artifacts`, `op_preserve` | `commands.py` 11778, 11821, 6123 | Save Evidence as text and as files, and issue upload tickets |
| `_add_source`, `add` | `commands.py` 4396, `add.py` 540 | Write the page of a text Source |
| `preserve`, `_render_sidecar`, `_sidecar_name` | `preserve.py` 742, 1626, 387 | Write an Evidence file and its page, and name that page |
| `discussion`, `transcripts` | `vocabulary/packs/core/page-fields.yaml` 97, 104 | Pointer fields that hold page links |
| `pointer_fields` | `page_fields.py` 243 | Gives the pointer fields of the registry |
| Readers of `pointer_fields` | `curation.py` 2127, 2207; `move_file.py` 768; `repoint_links.py` 204; `pointer_write.py` 401; `set_frontmatter_field.py` 158 | Treat a pointer field without naming it |
| `set_pointer_field` | `set_frontmatter_field.py` 420 | Changes one pointer field on an append-only page |
| `resolve_page`, `prefer_editable` | `page_names.py` 521, 512 | Find the one page of an exact name, and prefer pages that are not raw material |
| `AmbiguousTitle`, `PageTitlesWarming`, `PageLookupDeadline` | `page_names.py` 126, 138, 158 | Say why a title gave no page |
| `withheld` | `duplicates.py` 160 | Says whether the caller may not read a page in full |
| `in_append_only_tree` | `vault.py` 9193 | Says whether a page is in Sources or Evidence |
| `title_key` | `vault.py` 1196 | Compares titles apart from case and outer spaces |
| `_WIKILINK_DELIMITERS` | `client_artifacts.py` 3029 | The characters that a link cannot hold |
| `link_to`, `with_kept_links` | `transcript_links.py` 147, 199 | Write a link to a page, and keep links when a page is drawn again |
| Call of `with_kept_links` | `media_processing.py` 2084 | Draws the page of a media file again |
| `cite_as` | `commands.py` 11267, `mutation_terminal.py` 3367 | Names the saved pages for a later citation |
| `_warning_texts`, `_MAX_WARNINGS` | `mutation_terminal.py` 412, 314 | Choose and cut the warnings of a reply |
| `input_not_recorded`, `not_recorded_step` | `mutation_terminal.py` 756, 803 | Say which fields a repeat did not take |
| `_record_send_outcome`, `_picture_step` | `server_transfer.py` 1796, 1722 | Store the receipt of a send, and ask for a picture's meaning |
| `_replayed_evidence` | `client_artifacts.py` 1791 | Answers a held Evidence file that is stored already |
| `_fields_not_applied`, `_reused_capture` | `add.py` 1488, 1579 | Compare a repeat of a Source with the stored page |
| `fields_left_out` | `evidence_reuse.py` 141 | Does the same for Evidence |
| `correction_carry` | `add.py` 1469 | Gives a correction the fields that it omits |
| `silence` | `source_corrections.py` 450 | Leaves replaced Sources out of readers |
| `_capture_source_adoption`, `_preserve_evidence_adoption` | `client_artifacts.py` 1865, 2017 | Save a held file |
| `capture_source_artifacts`, `capture_source_correction`, `preserve_artifacts`, `_preserve_members` | `client_artifacts.py` 2207, 2602, 2715, 3043 | Save files, corrections and archive members |
| `derivative_key` | `source_imports.py` 76 | Tells two requests for one image view apart |
| `prepare_upload`, `_bound_reply`, `visible_saved_receipt` | `upload_handoff.py` 1120, 928, 276 | Issue a ticket, give its reply, and show a stored receipt |
| `_save_on_arrival`, `_save_source_on_arrival` | `server_transfer.py` 2102, 2221 | Run the save when the file arrives |
| `_saved_answer`, `_reused_upload_answer` | `server_transfer.py` 1702, 2340 | Give the answer to a send |
| `_bounded_outcome`, `_OUTCOME_LIMIT_BYTES` | `write_intake.py` 2788, 193 | Keep the outcome of a waiting save |
| `compact_source_outcome` | `write_intake_inputs.py` 120 | Shortens a long outcome |
| `_stored_details_admitted` | `write_intake.py` 5322 | Says whether a login may read stored details |
| `acquire`, `_reply_for` | `link_acquisition.py` 706, 1096 | Start a link fetch, and give its reply |
| `op_list_inbound_links`, `find_inbound_wikilinks`, `_underived_inbound` | `commands.py` 7343, `vault.py` 10963, 10774 | Read the inbound links, also of pages that are not derived yet |
| `link_summary` | `link_summary.py` 24 | Gives the links of a page read with `links` |
| `inbound_citations`, `for_hits`, `applies` | `page_citations.py` 101, 122, 227 | Read the citations of a page and of search hits |
| `_strip_page_provenance`, `_strip_unanswered_provenance`, `_marked_fields` | `governance/egress.py` 7692, 7747, 7794 | Remove or mark references that a caller may not follow |
| `TOTAL_BUDGET`, limits of the save tools | `tests/test_tool_schema_budget.py` 205, 255, 258 | Limit the size of the tool texts |
| `PROPERTIES` | `tests/test_no_answer_confirms_a_guess.py` 39 | The fields that the test of guesses fills |
