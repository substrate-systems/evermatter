## 1. Scope and latency classes

- [x] 1.1 Give every public command one latency class in `request_latency_contract.json`, and add the test that fails for a command without one.
  - Proof: `tests/test_request_latency_contract.py` passes, and it fails when a command is taken out of both rows.
- [x] 1.2 Record in `move-store-writer-out-of-process` which decisions D5 replaces.
  - Proof: its proposal names this change and the three decisions.

## 2. Pieces

Each task closes when its piece's own change archives. That change holds the piece's tasks and proof. Section 3 holds them for reads 1.

- [ ] 2.1 The judge of the installed service (`judge-core-commands-on-the-installed-service`). The check that a pull request passes is a later change of its own.
- [ ] 2.2 Reads 1 (section 3), reads 2 and reads 3.
- [ ] 2.3 The writer design, checked by an independent critic (`move-store-writer-out-of-process`).
- [ ] 2.4 Writes 1.
- [ ] 2.5 Reads 4.
- [ ] 2.6 Writes 2.
- [ ] 2.7 The ancillary commands.
  - [ ] When `schema.inspect` and the category tie save and inspect replies are served, add their read conformance cases (handed over from `relate-signals-and-widen-search` task 4.5).
- [ ] 2.8 The protocol, with a setting that brings the Python listener and its filter back until 2.9.
- [ ] 2.9 Retirement of Python's core paths, after an explicit approval.
  - Before it: the core computes the list of due items itself. Until then the worker computes it, and during a recall the engine asks the door's copy of it, never the worker (D1, D10).

## 3. Reads 1 (design D10)

- [x] 3.1 Answer page reads and records queries in the engine, and refuse every request that it cannot decide.
  - Proof: `native/test_read_page_parity.py`, `native/test_query_records_parity.py` and the parity tests beside them compare it with Python.
- [x] 3.2 Serve the owner's reads through the door, with the gate and the receipt.
  - Proof: `tests/test_read_door_serve.py` and `tests/test_read_gate.py` change the store, the policy and the writer in the middle of a read. `native/test_read_door_service.py` gets the worker's own reply from the real service.
- [x] 3.3 Compare live reads in shadow, and count what blocks the switch.
  - Proof: `tests/test_read_door_shadow.py`, and in `native/test_read_door_service.py` an engine that is wrong on purpose and one that is out of time.
- [x] 3.4 Cost nothing while the switches are off.
  - Proof: `test_with_the_defaults_a_service_runs_and_writes_nothing_for_a_door` in `native/test_read_door_service.py` finds each process and each file in a service with a shadow, and none of them with the defaults.
- [ ] 3.5 Read the counts of the shadow for page reads and records queries in the release that will serve: every difference, and the reasons for replies without a full comparison. Then switch the two on.
- [ ] 3.6 On the first day after each switch, read the samples, the share of each form that the engine handed back, and each `worker_busy` read.
- [x] 3.7 Before the first switch: compare a sample of the replies that the door has served with the worker's, and count them as the shadow does, so that every later release is judged live too.
  - Proof: `tests/test_read_door_on.py` has an engine that is wrong, a store that moves between the two replies, and the limits in number, time and memory. `test_a_sample_of_what_the_door_served_is_compared_with_the_workers_reply` in `native/test_read_door_service.py` makes the real engine's reply wrong under the real service.
- [x] 3.8 Before the first switch: let a door that is `on` rest as the shadow does after repeated deadlines, so that a slow engine cannot make every read wait.
  - Proof: `tests/test_read_door_on.py` counts how often a silent engine is asked, and `test_an_engine_that_hangs_makes_three_reads_wait_and_no_more` in `native/test_read_door_service.py` stops the real engine under the real service.
- [x] 3.13 Before the first switch: give a command back to the worker once a second read confirms that the door served a wrong reply, for the rest of the release or until its owner clears it.
  - Proof: `tests/test_read_door_on.py` has the confirmed difference, the ones that a second read does not confirm, a hidden page beside a store that moves, the other command, a door that starts again, a store that cannot be read and the owner's way back. The native test of 3.7 does it with the real engine and socket, and kills the door in between.
- [x] 3.14 Before the first switch: serve nothing while the launcher or the door is of a release that takes no sample, and let the owner withdraw a command without a restart.
  - Proof: `tests/test_read_door_on.py` offers a read as the launcher of 0.259.0 does, and withdraws and clears a command. `tests/test_read_door_end.py` has a door that keeps no samples. `tests/test_unattended_install.py` refreshes a launcher that lacks the read door.
- [x] 3.15 Take a withdrawal over to the next release: the command runs in the shadow there, although its switch says on, until `blocks_a_switch` of that release is empty, its warnings included, or its owner clears it.
  - Proof: `tests/test_read_door_on.py` has two releases with one store: a command that comes back after enough equal replies, one with a wrong reply in the shadow, the owner's decision in both directions with a third release after it, and the way back to the release that was wrong.
- [ ] 3.9 Turn the two commands on for the installed service, one at a time, each when it has what design D10 asks for.
- [x] 3.10 Publish the engine with each release and keep it in a folder of its own beside the service, without making a release or an install depend on it (design D11).
  - Proof: `test_the_read_engine_cannot_hold_up_or_fail_a_release`, `test_a_retry_publishes_the_engine_wheels_of_the_first_build` and `tests/test_read_engine_install.py`. Release 0.259.0 has its wheels on PyPI.
- [x] 3.11 Every install and upgrade on Linux fetches the engine of its own release from PyPI, with a check of who published it, and goes on without it when that fails (design D11).
  - Proof: `tests/test_read_engine_install.py` with invented wheels and the real uv, also for an engine that comes after the upgrade; `test_an_engine_that_comes_later_starts_without_a_restart_of_the_service`, `test_a_staged_release_fetches_its_read_engine_and_goes_on_without_it`, and `test_every_release_path_fetches_the_read_engine_and_ends_well_without_it`.
- [ ] 3.12 Take the lease credential from the door again: the worker states the owner of the collection store over the control link. Do this before `on` becomes anybody's default (design D10).
- [ ] 3.16 Serve the hook's recall over REST under a name and a switch of its own, within half of the hook's time limit (design D10). The code is there; this stays open until the command has the three results of design D10.

## 4. Reads 2, search (design D10)

- [x] 4.1 Answer searches in the engine in both layouts, and refuse every search that it cannot rank as Python does.
  - Proof: `native/test_search_parity.py` compares the replies, the records and the log rows with Python's.
- [x] 4.2 Serve the owner's searches through the door: the release of every page that a reply names, the receipt, the log row, a time limit of their own, and no wait for a known refusal.
  - Proof: `tests/test_read_door_search.py`. `native/test_read_door_search.py` gets the worker's own reply from the real service, and holds each known refusal against the engine's.
- [x] 4.3 Compare searches in shadow, and show what callers would wait with the switch `on`.
  - Proof: the same two files, and the scoreboard in both layouts.
- [ ] 4.4 Run searches in shadow in the service. If the release's time limit does not fit (design D10, *The limit is a constant of the release*), ship another one, and compare again from zero. Turn searches on when the command has what D10 asks for.
- [ ] 4.5 Before 4.4 or 5.6 turns a command on: decide from the shadow in the service whether the copies and the rehearsals of every command get a place of their own in the door. They get one when more than one in a hundred of the callers' searches and recalls found the shared place taken: `timed` in the `slots` lines of `handed_back` for the two commands, against their `reads` under `this_release`, less those handed back as `surface` (design D10, *One search or recall at a time*).
- [x] 4.6 Before 4.4 or 5.6 turns a command on: let searches and recalls read the names of files that the store does not own.
  The engine looks for the target of a link among the store's pages. When a file outside the managed folder alone has the
  linked name, Python shows the title of that file in an excerpt and the engine shows the name as written. A recall can
  also give another reason for a related page, or name a successor that Python leaves out. The page lookups of reads 4
  hold the rule already. Tests: one search excerpt, one related page and one replaced lead of a recall.
- [x] 4.7 Before 4.4 or 5.6 turns a command on: hand a search or a recall back when the order of two rows with one
  stored vector changes its reply. The engine ordered such copies by path, and the worker orders them otherwise.
  - Proof: a search and a recall over two pages with one text, in `native/test_vector_search_parity.py` and
    `native/test_recall_work_parity.py`, are Python's or are handed back.

## 5. Reads 3, recall (design D10)

- [x] 5.1 Answer recalls in the engine, and refuse every recall that it cannot put together as Python does.
  - Proof: `native/test_recall_parity.py`, `native/test_recall_day_parity.py` and the parity tests beside them compare the packets, the records and the log rows with Python's.
- [x] 5.2 Keep a copy of the worker's recall state in the door, and pass every recall while the copy may be out of date.
  - Proof: `tests/test_read_door_state.py`, and `test_what_is_due_since_a_moment_is_in_the_recall_right_after` in `native/test_read_door_recall.py`.
- [x] 5.3 Serve the owner's recalls through the door, and tell a caller each thing once.
  - Proof: `tests/test_read_door_recall.py`. `test_a_session_is_told_each_thing_once_with_and_without_the_door` in `native/test_read_door_recall.py` plays one session with the worker alone and with the door.
- [ ] 5.4 Compare once-only recall decisions from the same conversation state. Check the proposal, claim, and fitted reply without recording a replay.
  - Proof: `tests/test_read_door_judge_parts.py`, `tests/test_read_door_recall.py`, and the session sequence in `native/test_read_door_recall.py`.
- [ ] 5.5 Serve what the hook of a coding agent asks over REST: its recalls (`/api/recall_context`) and its searches (`/api/search_memory`). The recalls are done: the door has a route and a switch of their own for them (`activate_context_rest`, off by default), and the judge reads their replies. The searches have a route and a switch of their own too (`ask_memory_rest`, off by default), for the form that the hook sends. Close the task when both are on and their replies agree on a real service.
- [ ] 5.6 Run recalls in shadow in the service, and check the time limit as in 4.4. Read the reasons for replies without a full comparison first. Turn recalls on when the command has what D10 asks for.
- [ ] 5.7 Give the engine a timed series of its own in `latency-measurements.yml`, for page reads, records queries, searches and recalls, and run `native/test_recall_day_time.py` there. This comes before `on` is the default of any read command.
- [x] 5.8 Have the worker send the English word sets of `recall/anaphora.rs` and the due-word pattern of `recall/units/session.rs` in the frame, so that a changed list has one place.
  - Proof: `test_a_recall_sends_each_word_class_that_the_engine_reads` in `tests/test_read_engine_literals.py`, `test_a_warm_engine_follows_a_changed_grammar_word` in `native/test_recall_conversation_parity.py`, and `test_a_warm_engine_follows_a_changed_deadline_word` in `native/test_recall_units_parity.py`.
- [ ] 5.9 Before Python's core paths retire: port each form of the four commands that goes back to Python today, or take it out of the command by a decision of its own. The reason in the status stands in brackets. Where one argument alone sends a request back, the reason ends with the name of the argument, as in `args_unported_more`.
  - Every command: a page read over REST (`surface`). A vault that Python reads from its files (`file_mode`), and one with governance state that the engine does not decide on (`governance`). A vault whose reserved paths the worker could not check (`held_fs`), a page with a shape, a field or a type that the engine does not render (`page_unported`), and a name that the engine neither resolves nor can prove to name nothing (`name_unresolved`).
  - Page reads: a page of the vault's own folder that is named by its path (`name_unresolved`) and a skill there (`page_unported`), in the root layout. The part `brief`, a continuation that a page may have given (`more`), an offset past the end of a long text, two options at once, and every option but `unit_ref`, `frontmatter_only`, `include_raw`, `offset` and `links` (`args_unported`). The list of a page's units where the page holds readings or is a video's (`page_unported`), though the read of one unit of it does not go back. The part `history` with an option or a next page, of a page with earlier versions kept, of a text that is cut, or where the log is too long or names what the engine does not decide (`history_unported`). The links to a page while any page waits for its derived rows (`derivation_behind`, or `derivation_failed` once the derivation of one has failed), the links to a page that more pages link than one read decides (`linking_pages`), and the links to a page whose path one of them writes in another letter case (`link_case`), or whose name an earlier release kept as a quoted header writes it (`link_escaped`). A page or one unit with stored links in the cases that design D8 of `show-stored-links-on-page-reads` names (`link_vocabulary`, `link_place`, `link_page`, `link_correction`), one unit of a store that has no table of stored links (`unit_links`), and citations that the engine does not render, or that a corrected source has to look up (`citations`). A page that has an approval (`approval`), and one that another page replaced where the receipt cannot be checked, or where the read asks for the file, the history, the units or a window (`replaced`). A read that ends in an error, except where no page has the name, where `more` is no continuation and where the page takes no offset: the engine proves these three, with Python's own words from the frame. For the part `history` it proves none of them.
  - Records queries: every action but `query`, `find_title` and the list of collections, a `detail` other than `full`, a continuation of another query or of rows that changed since, an aggregate `profile`, and `latest` beside child tables or by a column whose values Python prints otherwise than they are stored, such as a number with a fraction, a switch, a list or a link (`args_unported`). An `output_format` other than `json`, a filter on a link in its old spelling, and a filter, a sort or a group by a list of links (`args_unported`). An export or an aggregate with a row that holds a route, which Python respells (`page_unported`). A title lookup whose reply goes on after one page, whose index of row names is absent, unreadable or made by other rules, or where one collection cannot give its matches (`title_names`). While row names are off, a title with more rows than one page (`page_unported`). In the root layout, a query of a collection by a title that none has (`name_unresolved`): Python judges the title as a path there, which can leave a receipt. The list of collections too, until the door can tell that the worker's count of waiting notes missed a save (`full_list`). The engine keeps its answer to that list for then; until then only the tests use it. Storage or a schema that the engine does not read (`collection_shape`), and a row with a link whose text Python derives (`projected_links`).
  - Records queries with child tables: a title lookup while row names are off (`collection_shape`), a filter or sort on the table field, and a query that expands the child rows (`args_unported`).
  - Searches: the pack of a `deep` search, which Python makes in the door. `deep` with `graph_enrich` (`graph_enrich_unported`), a `deep` question within `projects` (`projects_unported`), and a search that the reranker may order again (`reranker`). The options `mode`, `relations` and `pending_write_refs`, `result_level` for passages, and a filter that compares something other than what a page states (`args_unported`). The numbers of the categories (`list_categories`) in a search of pages, and related categories (`widen_categories`) in a search of pages, with a check of relations or of dimensions, or without a complete list (`args_unported`). A list with related categories that holds more statements than the engine reads whole (`not_ported`). `people` with words that rank by vectors or pictures, or with filters (`people_unported`), among more pages than the search ranks (`people_depth`), with a name that the faces do not hold (`people_unknown`), and where the stores of the faces cannot be read or changed meanwhile (`people_store`, `people_moved`). A list without words at a `limit` under one (`search_limit_unported`). The full form of statements by words where vectors rank. The full form of a statement with links, relations or characters outside ASCII. Statements by words within `projects` when the search names no category or kind (`unit_search_unported`). Over REST, every form but the hook's (`search_rest_args_unported`), and a hit that shows a link to no page of the vault, a part of a link, or a link by address (`search_rest_links_unported`). A question in a script whose words Python reads by rules that the engine does not hold (`question_stemmer`). A list of the newest pages that would hold a page of a Source which the search does not reach (`page_unported`). A small dataset whose values match (`dataset_values`), and a question that is too long to rank in time (`question_too_long`).
  - Recalls: `pending_write_refs`, `include_timings` over REST or in full detail, `purpose`, a conversation or a `task_refresh` without a turn, and a continuity token that names methods (`args_unported`). A host whose model orders the leads, and a longer word of the turn that holds two names of one page, both of the greatest length, or a word without spaces that holds a shipped cue (`not_ported`). A subject that adds up, orders by, groups by or shows a field below an undeclared one (`collection_shape`).
  - Searches and recalls: a way to rank by vectors or by pictures that the engine does not carry (`vector_lane`, `image_lane`). The settings that leave them to Python (`surface`; `read_engine_settings.py` lists them).
  - What the worker still tells or finds for a recall: the upkeep item (`upkeep_due`), the episode advice (`episode_due`), and the list of what is due.
  - What the door hands back after the engine has answered: a refusal, which the worker words itself (`refused`), a reply that the release step changes in a place that the worker counts or cuts (`scrubbed`), one that names a page that may not leave (`withheld`), that leaves only in part where the read needs it whole (`released_in_part`) or that was replaced (`links_to_replaced`), and one that is too large (`reply_too_large`). A connected collection whose scheduled refresh is due or runs (`coverage_moves`), and one whose coverage the door cannot read from the store (`coverage_unread`). A records reply with text under a name that holds `handoff`, `prompt` or `resource`, while the engine keeps no list of the vault's folders (`names_unlisted`): the release step looks up the file names in that text, and the door would list the vault for each read. The engine keeps no such list where access rules stood when the door started, or where the door answers records alone.
  - This list is not complete. Before the task closes, every reason in `Reason` (`protocol.rs`) and every `Pass` of the door has a line here, or is named as one that passes by itself. `args_unported`, `not_ported` and `surface` each stand for many forms, so each place in the code that gives one of them needs its own line.
- [x] 5.10 Before any command is turned on: bring a walk for the private files that a name change crossed forward by the log of name changes, in place of a third walk that holds every change back. That walk stays for what the log cannot explain (design D10, *Serving*).
- [x] 5.11 Before any command is turned on: give the second look at a wrong served reply a place in the door that no copy and no rehearsal can take. It waits there for up to five seconds (design D10).
- [ ] 5.12 Before any command is turned on: read the memory of the door's Python process against its limit after a day in shadow (`EVERMATTER_READ_DOOR_MEMORY_MB`). Raise the limit or keep less when the door comes near it (design D10).
- [x] 5.13 Before reads of records are turned on in a vault that is its own root folder: measure them there. At that time the engine listed no folder of such a vault, so the door listed the whole vault for each read (design D10). Measured through the real service on a made-up vault of that layout: with no rule, with a deleted page, and with a deleted page and a rule; for records with and without a column whose name marks free text, because such a column made the release step list the vault once more. A counter in the door's process showed each listing. The door served every read within the time set for this task. Today it does not make that second listing: a reply with text in such a column goes to the worker (`names_unlisted`, 5.9), and the door serves the rows without.
- [x] 5.14 Before any command is turned on: log a private folder before it is made, so that a list of the private files made meanwhile has it (design D10).
- [x] 5.15 Before searches are turned on: rank the pages by their words on the text index alone, and read only the rows of the best pages. Reading one row for each hit takes seconds when the rows are not in memory.
- [x] 5.16 Before recalls are turned on: the same for the ranking of a recall in a vault without access rules (`recall/reach.rs`). Both rankings share one loop (`search::lexical::best_first`).
- [x] 5.17 Before 4.4 or 5.6 turns a command on: compare the summary of a recall for the person also when only one of the two
  replies could name its caller's unsettled saves. Only the words about the saves stay out of the comparison.
  - Proof: `test_a_wrong_word_beside_what_a_summary_says_of_saves_is_a_difference` and the tests after it in
    `tests/test_read_door_shadow.py`.
- [ ] 5.18 Decide together in Python and Rust how to read a legal child table when its row schema requires a cell that no column shows. Python can withhold the collection because the projected row lacks the required cell.
- [ ] 5.19 Check the release records for each search and recall page before filtering. Keep withholding evidence even when Python cannot answer.
- [ ] 5.20 Compare retained entries, fit evidence, receipts, and logged scores. Let a complete worker read judge the original packet whole when the worker's first reply was cut short.
  - Proof for both tasks: `tests/test_read_door_judge_parts.py`, and for 5.19 `tests/test_read_door_release_store.py` with a store that the product wrote. For 5.20 also `tests/test_find_referents_envelope.py`.
- [ ] 5.21 When the counts of 5.6 show that missing lists of titles take too many recalls out of the comparison: bring the worker's list of titles up to date with each commit, as the list of the recall's own pages is already. Measure a save and a recall on a large vault before and after.
- [ ] 5.22 Ask Python once more also when it no longer holds the marks of a read and its reply shows that it was cut short or had no list of titles. Today such a pair counts as a difference without a second read, because only the marks say so.
- [ ] 5.23 Decide whether a second read may settle a line that the door's own release alone took out beside a worker that was cut short. Today it counts against the engine at once, also when the cut reply never held that line.
- [ ] 5.27 Decide whether a command that was withdrawn for a proven wrong reply may come back on the next release's own comparisons alone.
- [ ] 5.28 Give the latency judge a limit below one second for the commands that the core serves.

## Cloud cells (design D19)

- [x] C1 Build the matching engine and notices into the Cloud image. Check an offline start under the pod restrictions.
- [x] C2 Share the worker's sign-in, gate, release checks and save queue for page reads and row queries. Prove Python fallback.
- [x] C3 Exercise child failure, readiness, shutdown during a save and rollback. Measure the worker, engine and whole cell under load.
- [ ] C4 Before rollout, wire the setting through the platform and qualify both commands on the serving image under D10.
  - Run both commands in shadow in the first cells and read `read_engine.comparison` there. Set a command to `on` only when nothing forbids it.
  - Bound the engine's memory with a limit that the kernel enforces, such as `RLIMIT_AS` with room for its mapped files. Today the supervisor only compares the resident memory with the grant at each probe.
  - The engine's temporary SQLite files share the cell's in-memory `/tmp` with the gate. `PRAGMA temp_store=MEMORY` is left out: a sort would then hold all its rows in the engine's memory, and nothing keeps that within the grant. Decide it together with the limit above, or give those files a small volume of their own.
  - Before `record_memory` is `on` in any cell, measure it at saturation with overlapping queries and saves, and measure there what a native try costs when Python answers in the end.
- [x] C5 Compare both programs inside a cell, in the shadow and for a sample of the served replies. Give a command back when a served reply is confirmed wrong, and say the counts in the readiness reply.

## 6. Closure

- [ ] 6.1 On the installed service, every command in `programme-public-warm` meets its row over one window, on Linux and on Windows.
  - Proof: a private report names the release and the window for each command.
- [ ] 6.2 Archive this change with `openspec archive`. Run the strict gate before and after.
