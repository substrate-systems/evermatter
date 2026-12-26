# Where an excluded page is judged

## Context

Two things hide a page from a restricted caller. A rule of the policy withholds it from that caller, and `_access.yaml` excludes it for every caller. This change promises that a restricted answer never tells whether a hidden page exists, so both must give the answer that an absent page gives.

The reviews of this change found two kinds of fault.

- **A function asked the policy and forgot `_access.yaml`.** Each repair added the question to the function that the review named, and the next review found the next function. The tests hid pages with a rule only, so none of them could fail for an excluded page. This design is about that kind.
- **A stored plan showed or made a name from a text that the caller does not read in full.** The proposal closes that kind under "No name is made from a title that hides something". A test there lists each function that turns a text into a file name.

## Goals and non-goals

For a restricted caller, an excluded page is a withheld page. The code that decides whether a page is withheld decides this too, so no reader and no door has to remember it.

For the unrestricted owner, a closed folder is absent too, from every reply and from the first request after it is closed (D7).

The owner's writes in a protected folder are not part of this change.

## Decisions

### D1. Two places judge the exclusion of a page

Most decisions about a page go through one of two places. One is SQL and gives the store's rows, the other is Python and decides one path. Neither can call the other, so the exclusion stands in both.

| Place | What passes through it |
| --- | --- |
| The inner governed view of a store connection (`governed_views.install`). A page that `_access.yaml` excludes is at level 0 there, before an override, a scope set or the stale route counts. | Every `released_*` view, `named_pages`, the page cut of each floor, and what reads them: catalogues, counts, graph rows and edges, inbound links and link targets |
| The content floors of a path (`content_permits`, `content_permits_filter`, the batch form `_stored_admission_many`, and the form that reads no bytes, `_release_level_for_path_only_snapshot`) | `release_level_for`, downloads, `page_visibility`, the walk and page filters, listings, search hits, units, pointers, path levels, the duplicate check and every write door |

Both take the exclusion from `access.request_indexable_filter`, which reads the file once for a request, and both ask `caller_restricted` who the caller is.

An earlier draft filtered the finished page cut and asked again in the walk filter, in the reference gate and in the check of a hit's successor. It missed what reads a view without a cut. A restricted caller that asked for the inbound links of a visible page got a row, a count and a line of text from an excluded page. Those extra checks are gone.

A few functions decide without either place, and ask `_access.yaml` themselves:

- **The reference gate** (`_ArtifactReferenceGate._permits`) asks before it asks the floors, because in a vault without rules its answer is another one (D3).
- **Collections** decide the rows of a store and their plain files in one operation of their own, which holds the access rules beside the policy (`content_available`).
- **A few checks that read no page**: the folders of a listing, a notice about a missing store, the target of a late advisory whose page is deleted, and the candidates for a duplicate.

`tests/test_page_deciders.py` lists each function that calls the policy's decision, asks for the scopes of a path, takes a level from its path alone or reads a released view, with what gives it the exclusion. It fails on a function that the list does not name. When it fails on a function that decides nothing for a caller, the author of the change adds one line with the reason, and nobody else waits.

One check in the dispatcher, over the finished answer, was rejected. A title, a count and an error code no longer show which page they came from.

### D2. The answer is the one that a withheld page already gives

Apart from the cases under "What stays open" in the proposal, a reader or door already answers for a withheld page like for an absent one, and this change tests that. An excluded page takes the same path, so it needs no answer of its own.

A search reports a scene or a part as its parent, and filters it by the parent's fields. **A parent that the caller may not see counts as absent**, whatever hides it (`egress.hidden_parents`). The page of a scene or a picture then stands on its own and only its own fields count, and a part is not reported, as without its source. Otherwise a search would leave the page out, or find it by a tag of the parent, only when the parent exists.

A frame in the folder of its video, a part of a long Source and a member of a container take their scopes from their parent. **An excluded parent lends no scopes**, like a missing one, so in a vault with rules its child is withheld from a restricted caller. The unrestricted owner excluded only the parent and still reads the child. The child has a path of its own, so `_access.yaml` need not name it. Both places ask, and only for a restricted caller:

- Per path, each place that reads scopes to decide for one caller names the parents that `_access.yaml` withholds from that caller, and the kernel refuses such a parent before it reads it (`membership.parents_withheld_by`). The places are the content floors, `egress.deciding_scopes`, the replay of a held proof, the check of a late advisory, and the write check with its ceiling (`connector_boundary._membership_sets`, `require_write`). A write must ask too: its refusal, or the page that a writer files beside the scenes with a guessed `parent_media`, would tell that the parent exists. Three decisions hold for another reader than the caller, so they refuse an excluded parent whoever asks (`membership.excluded_parents_absent`): whether a deletion or a restore is governed, because the copy in the trash leads to no parent and the deletion decides for every later reader, and whether the source of a bridge still holds. Everywhere else the kernel refuses none. A test lists each function that reads scopes and does not ask, with its reason, so a new one that decides for a caller fails there (`tests/test_page_deciders.py`).
- The store keeps the child's scope set, which holds the parent's scopes, with the parent's path (`inherit_path`). The inner view asks for that path at read time (`AdmittedView.parent_excluded`), so an exclusion after the build counts at once. The derivation of a scope set never asks the access file: the stored set is the same whether the parent is excluded, so the removal of an exclusion counts at once too.

The picture of a scene, and any other file with a page that describes it, takes its scopes from that page, and the picture of a scene from its video too, where a rule selects by a field such as a tag. **An excluded page or video lends none there either** (`membership._require_open_companion`): the caller gets the answer for a file without its page, which is withheld. A picture also needs the page of its video, as the page of the scene does.

In a vault without rules nobody reads the parent's scopes. The child stands on its own there, whether the parent is missing or excluded.

The sensitivity classes of an excluded page still reach the pages that cite it. A class can only withhold, and an exclusion must not release a page that repeats sensitive text. So where rules use classes, a citing page can be withheld that would be open if the cited page had never existed. That holds for every withheld page and is older than this change. The lists of what may differ name it.

A parent with a protected name still takes its page along. That name is judged without its page, so the answer is the same whether the parent exists.

A restricted caller could already read such a page by its path. Now a search finds it too. The cost is a search that no cache keeps between requests, because the answer depends on what this caller may see.

The trash keeps a record beside each copy, and the name of the record holds the path of what was deleted. A listing decides a page by its path or its text, and a record has neither. So the walk filter shows a record to a restricted caller only with its copy: the record of a page when the page shows, and the record of a folder when a file in it shows (`egress._trash_record_filter`). The list of the trash asks the same filter.

### D3. Without rules, a reference to an excluded page stays as written

A vault without rules can still have an access file, a RAW page or a remembered deletion. Its answers never mark a reference to an absent page. A marker or a dropped entry for an excluded page would therefore tell that the page exists. So the page's text, rows and hits are withheld there as in every vault, but a text that only names the page keeps the name (`_named_as_absent`).

The text gate, the gate of a packet, the search results and the filter of listed entries use this one rule. It asks whether the vault has rules, and not whether it remembers a deletion. Otherwise a deletion in one folder would change how a reference to another folder reads.

### D4. A kept decision names the state of `_access.yaml`

Verdicts and page cuts are kept between requests under a key that names all that they depend on. When the file withholds a page from the caller, the key of a verdict and the key of a cut also name the file's fingerprint. So an edit of the file, and the removal of it, take effect with the next request. A verdict about an excluded page is kept like any other, under that key.

For the unrestricted owner, and in a vault that excludes nothing, the keys are the same as before.

### D5. The cost falls on a restricted caller

- **A search.** It is made anew for each request of a restricted caller, in every vault, and each step of it decides each parent of the pages that it found once.
- **A path.** The floors compare the path with the entries of the file. No page is read for it.
- **The store.** SQLite calls Python for each page that a statement decides. A page cut decides every page, so it makes one call for each page of the vault. The cut is then kept across requests, and the next one is made after a commit, an edit of `_access.yaml` or a change of the caller's levels. The cut leaves out the excluded pages itself, so nothing filters it a second time.

In every other case a statement reads one flag, and a path takes one look at an answer that the request already holds.

### D6. The tests run for both ways to hide a page

The tests build the same vault with and without the hidden pages and compare the answers. The fixture in `tests/_hidden_by.py` runs each of them twice: with a rule that withholds the folder, and with an access file that excludes it. A read, a door or an argument that is added to those tests is tested for both, on a vault of files and on a vault with a store. The slowest module, `tests/test_derived_identifier_egress.py`, runs the access file on the vault with a store only: the entry is decided by path, alike in both kinds of vault, and the smaller modules run every combination.

An access entry names a place, a folder or one file. Where a test hides pages by a pattern of their names, that part stays with the rule, and an excluded folder stands beside it.

More tests cover what the doubling cannot: a hidden parent in each search mode and filter; the scenes and parts of an excluded parent, which the whole-folder cases hide with it; the exclusion is written after the vault was read, and removed again; each function that decides about one page is asked directly; and each governed view is read for an excluded page.

### D7. The shared reads leave closed folders out, for the owner too

The floors and the governed view decide for a restricted caller. The owner passes neither, and most replies that still named a closed page to the owner came from a walk or a stored row that nobody filtered. Each repair of one reply left the next. So the shared reads give no closed page, and a reader that needs one says so in the call:

| Shared read | What it leaves out | The exception |
| --- | --- | --- |
| `find_corpus.corpus_paths` and `corpus_sources`, and `corpus_pages` over them | Closed pages, of the disk and of the store | `with_closed_pages=True` |
| `source_corrections.silence`, which the readers of stored rows, caches and sidecars ask for replaced Sources | Rows of closed pages | `with_closed_pages=True` |
| The lookup of a link's name in `vault` | Closed pages, as a target and as a second page of the same name | `visible=vault.every_page` |
| `trash_metadata.deleted_from`, which the access rules ask about a path in the trash | A copy whose page lay in a folder that is closed now | None |
| `context_views.CallerView.sees` | Closed pages in the memory map, the profiles, the skills and the catalogue | None |

A reader of its own rows, for which none of these fits, uses `access.open_rows` in its SQL, or `access.without_excluded` on a report that was made before.

These read closed pages on purpose:

- The resolver of link names, the catalogue, the index of the working set and the corpus context of the semantic checks are kept over a change of the access file. Each lookup in them filters.
- The word index and the graph upkeep compare their rows with the pages that exist. A row of a closed page is not one of a missing page.
- The producer of governance edges: a rule reaches a page through a link, whoever may read the pages between.
- The relayout: a closed page moves too, and the links to it follow.
- The host commands for the migration, the cutover and the export of collections take every collection. The same preview over a tool leaves the closed ones out.
- `evermatter doctor` counts the whole store of media work, and the ledger of media bindings covers every page.

The conversion of originals to shared storage and the repair of Markdown originals leave a closed file as it is, and do not count it.

One filter over the finished reply was rejected for the owner as it was for a restricted caller (D1): a count and a title no longer show where they came from. Wrapping `egress.restricted_release_filter` was rejected as well. Its result carries the page cut of the store, and a wrapper would lose it, so an owner with a closed folder would pay one decision for each page.

The graph treats a link into a closed folder as a link to no page when it derives its rows. A refused page loses its own rows only. Before, it also took along the edges that other pages wrote toward it, so the order of a rebuild decided what was left.

A vault that closes nothing takes one look at the access rules that the request already holds.

### D8. One test asks every reading mode

`tests/test_every_reading_mode_and_a_closed_folder.py` takes the commands and their modes from the registry. It asks each one in two vaults, of which one holds the closed folder, as the owner and as a restricted caller, on a vault of files and on a vault with a store. It asks before the folder is closed, right after it, and after the indexes were made again. An answer that does not change while the folder is open proves nothing, so such a mode fails the test unless `UNMOVED` gives the reason. A new mode is asked without a line in the test, and it fails when its answer cannot tell the vaults apart.

The author of a new mode adds a question or a reason, and nobody else waits.

## Risks

- **A closed page that a reader should have seen.** Code that works on every page and forgets the exception leaves the page as it is and does not count it. The tests of the relayout, of the conversion of originals and of the graph ask for a closed page.
- **The view and the floors disagree.** Both take the exclusion from the same function, and the tests on a vault with a store use both.
- **New code decides about a page without either place.** The list of deciders fails on a new function that calls the policy's decision, asks for the scopes of a path or reads a released view. It cannot see a statement that reads the stored tables, or the view that the product's own code reads whole. Most such statements select candidates that a later step decides, and one forgot the parent of a candidate. The tests with and without the hidden page are what finds such a statement, so a new search mode or filter belongs in `tests/test_hidden_parents.py`, and a new read in `tests/test_references_by_view.py`.
- **The last filter of an answer keeps an excluded entry in a vault without rules.** `filter_withheld_entries` and `classify_units` drop nothing there, because they cannot tell an entry about an excluded page from one that only names it (D3). The reader before them must leave the page's own entry out, and the tests ask the readers.
- **A second engine answers some reads.** It serves the unrestricted owner alone and hands every other caller to this code.
- **A caller that relied on seeing an excluded path** loses it. That is the purpose.

Undo: revert the change. Nothing is stored that an older version reads wrongly, because the kept verdicts get other keys.
