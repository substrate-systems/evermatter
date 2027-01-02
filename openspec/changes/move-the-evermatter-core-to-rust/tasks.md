## 1. Scope and latency classes

- [x] 1.1 Give every public command one latency class in `request_latency_contract.json`, and add the test that fails for a command without one.
  - Proof: `tests/test_request_latency_contract.py` passes, and it fails when a command is taken out of both rows.
- [x] 1.2 Record in `move-store-writer-out-of-process` which decisions D5 replaces.
  - Proof: its proposal names this change and the three decisions.
- [ ] 1.3 Audit the core's saves once a day, off by default, and report the result in the service's status.
  - Proof: `tests/test_save_audit.py` passes. `native/test_served_saves.py` audits the saves of the core itself without a difference.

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
- [ ] 2.10 A core that can be neither closed nor killed stops the shutdown of the service from passing in silence. Today `collection_store/runtime.py` writes a warning, and nothing that a person reads tells of it. It holds back no switch: a core that its service cannot stop saves nothing once the service is gone.
  - Proof: a test holds such a core through a shutdown, and the service's next status names it.
- [ ] 2.11 Before a store-mode vault takes a source erasure: `source_eraser.py` also removes the text from the save journals of the core, from those that the folder `held` keeps for an open finding, and from the `core.result.*` rows. They keep it for days after a save, and the folder `held` keeps it until the owner closes the finding. A note that cites a source writes a link into the page of the source, so the journals of `create_note` and `supersede_note` hold that page too. The erasure of a store-mode vault is refused until then.
  - Proof: a test erases a source that the core saved and that a note of the core cites, one of the two saves with an open finding. It finds the text in no journal, no kept journal and no row, and the status says that the journal of the finding is gone.
- [x] 2.12 Before `save_evidence` or `save_source` may be switched on: a file that Python placed for a core which then died, and that the importer registered before the save was settled, goes or is named for the owner. It stays, because a person can have written in it or linked to it since, and the row of the save names it: the notice of unsettled saves and the status of the save both show its path.
  - Proof: a test imports the placed file between the death of the core and the settling of its save, and finds the path in the notice and in the status. Without the import the file goes.
  - The export of a pack places a file too, and `save_settle` treats it the same way. An export has no row in the intake, so the refusal of a retry is what names its file. When nobody sends the export again, the finished zip stays in the folder of exports, and nothing names it.
  - Proof: `test_an_export_whose_process_died_is_made_once_or_its_file_is_named` sends such an export again. Without the import the zip is made anew, and after it the refusal names the path.
  - Ran on 1 January 2027, passed: `test_a_file_that_the_importer_took_up_before_its_save_was_settled_is_named` and the test of the export.
- [x] 2.13 Before `save_evidence` or `save_source` may be switched on: a save that a retry or the sweep settles gets the same work after it as one that answers its own call: the reading of its file, the release of the upload, the names of its tables and the notice of what a text is near to. The sweep also does it for each stored file of a call of several.
  - Proof: a test settles such a save by a retry and by the sweep, and finds the same work done as after a save that answered. In two more cases the call died after that work, or its upload was already gone.
  - Proof: the test of the export above also settles one that had landed. The retry gives the stored answer, runs `save_door.follow_saved` once and leaves the zip as it is. An export has no other work after it.
  - Ran on 1 January 2027, passed: `test_the_retry_that_settles_a_save_does_what_follows_a_commit_and_no_later_one_does`, `test_a_settled_save_gets_the_work_of_one_that_answered` and `test_the_sweep_does_what_follows_each_stored_file_of_a_dead_call`.
- [ ] 2.14 Before the door hands saves over (`save_settle.arriving`): `IdempotencyStore.run` also does the work after a save whose token arrives with the request and is already saved. Today it only answers there, with and without a key, and only a test comes in this way.
  - Proof: a test hands over a token that is saved, and finds the line in the log and the heat once.
- [x] 2.15 Before `save_evidence` or `save_source` may be switched on: the folder of the core's journals outlives a loss of power right after a vault's first save that places a file. `Route.grant` makes the folder and does not sync the one above it. It runs at every save, so it syncs only when it made the folder. Every command of the core passes there, the exports of packs too.
  - Proof: a test counts one sync of the folder above at the first grant, and none at the next.
  - Ran on 1 January 2027, passed: `test_the_folder_of_the_journals_is_made_to_last_once`.
- [ ] 2.16 Before bin saves may switch on, prove that Python places the side file and the core records its move (design D17).
  - Proof: `native/test_save_bin.py` compares the rows and files of both writers and checks refusal, a late rename and a dead writer.
  - Proof: `note::lifecycle::delete::tests::a_side_file_prepared_for_one_slot_cannot_commit_to_another` checks a change of slot.
  - Proof: `tests/test_save_audit_bin.py` finds no difference in a right deletion, also when somebody changed the side file later, and turns the command off when the side file is lost or changed right after the save.
  - Proof: `native/test_saves_right_after.py` checks each of these saves of the engine right after its commit, and a wrong deletion in `native/test_save_withdrawal.py` gives the command back to Python with the page recoverable.

- [ ] 2.17 The owner reads a wrong save and closes its finding from a chat, with the confirmation of the kept saves (design D12).
  - Proof: `tests/test_write_intake_settle.py` reads and closes through the public tools, and checks a later finding, a damaged record and callers with limited access.
  - Proof: `tests/test_write_intake_confirmation.py` closes a finding at the signed-in page, and reads its labelled values, also that the command stays off.
  - Proof: `tests/test_save_findings_access.py` walks every way out of the process for each kind of caller and rule, beside the store and with a bound writer, and compares each refusal with the one for a save that does not exist. `tests/test_local_ingress_worker.py` does that with a real sign-in over REST and MCP.
  - Proof: In a vault without a rule whose store holds a collection, `tests/test_save_findings_access.py` reads and closes a save through the dispatcher and the thread of the store, for the owner at the machine, with the REST key and signed in. A real sign-in does so over REST and MCP up to the link.
  - Proof: `tests/test_save_findings.py` compares the status and the notice with what `dismiss` returns, with and without a public address. It moves, renames and deletes the page of a save and puts another one in its place.

## 3. Reads 1 (design D10)

- [x] 3.1 Answer page reads and records queries in the engine, and refuse every request that it cannot decide.
  - Proof: `native/test_read_page_parity.py`, `native/test_query_records_parity.py` and the parity tests beside them compare it with Python.
- [x] 3.2 Serve the owner's reads through the door, with the gate and the receipt.
  - Proof: `tests/test_read_door_serve.py` and `tests/test_read_gate.py` change the store, the policy and the writer in the middle of a read. `native/test_read_door_service.py` gets the worker's own reply from the real service.
- [x] 3.3 Compare live reads in shadow, and count what blocks the switch.
  - Proof: `tests/test_read_door_shadow.py`, and in `native/test_read_door_service.py` an engine that is wrong on purpose and one that is out of time.
- [x] 3.4 Cost nothing while the switches are off.
  - Proof: `test_a_service_runs_and_writes_nothing_for_a_door_that_is_off_and_reads_with_one_by_default` in `native/test_read_door_service.py` finds each process and each file in a service with a shadow, and none of them with the engine off.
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
- [x] 3.9 Turn the two commands on for the installed service, one at a time, each when it has what design D10 asks for.
  - Proof: the defaults of a local managed service on Linux follow the changed rule of D10 (*Whose evidence*): `read_engine_defaults.py`, `tests/test_read_engine_defaults.py`, and a real service with nothing set in `native/test_read_door_service.py`.
- [x] 3.10 Publish the engine with each release and keep it in a folder of its own beside the service, without making a release or an install depend on it (design D11).
  - Proof: `test_the_read_engine_cannot_hold_up_or_fail_a_release`, `test_a_retry_publishes_the_engine_wheels_of_the_first_build` and `tests/test_read_engine_install.py`. Release 0.259.0 has its wheels on PyPI.
- [x] 3.11 Every install and upgrade on Linux fetches the engine of its own release from PyPI, with a check of who published it, and goes on without it when that fails (design D11).
  - Proof: `tests/test_read_engine_install.py` with invented wheels and the real uv, also for an engine that comes after the upgrade; `test_an_engine_that_comes_later_starts_without_a_restart_of_the_service`, `test_a_staged_release_fetches_its_read_engine_and_goes_on_without_it`, and `test_every_release_path_fetches_the_read_engine_and_ends_well_without_it`.
- [x] 3.12 Take the lease credential from the door again: the worker states the owner of the collection store over the control link. Do this before `on` becomes anybody's default (design D10).
  - Proof: `test_the_worker_asks_the_coordinator_for_a_door_that_holds_no_credential`, `test_the_engine_and_the_door_get_no_secret_that_they_do_not_need`, and `test_a_door_reads_the_collections_without_the_credential_of_the_lease` with a real service.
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
- [x] 5.7 Give the engine a timed series of its own in `latency-measurements.yml`, for page reads, records queries, searches and recalls, and run `native/test_recall_day_time.py` there. This comes before `on` is the default of any read command.
  - Proof: the job `read-engine-latency` and `native/test_read_times.py`.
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

- [x] C1 Build the matching engine and notices into the Cloud image. The build of the image starts the engine without a network.
- [x] C2 Share the worker's sign-in, gate, release checks and save queue for page reads and row queries. Prove Python fallback.
- [x] C3 Exercise child failure, readiness, shutdown during a save and rollback. Measure the worker, engine and whole cell under load.
- [ ] C4 Before rollout, wire the setting through the platform and qualify both commands on the serving image under D10.
  - Conditions of the first shadow: the image gives the engine its kernel limit (C6). The cell's own peak and that limit fit into the pod's memory grant together, or the grant grows by the limit. The controller and the image that keep the comparison's file out of the backups are both out.
  - Add the three settings to the controller, first for named cells and then for all alike, because each cell opens its commands by its own comparisons. Write the operator's steps with them: how to set a command to `off`, what the restart interrupts, and where to see the result.
  - Run both commands in shadow in the first cells and read `read_engine` on their health-only port. Before a command is set to `on`, a person reads its warnings, `if_on_ms` and `late_if_on`. It gets `on` only when the engine's times there are no slower than Python's, in the median and in the slowest twentieth.
  - Before `record_memory` is `on` in any cell, measure it at saturation with overlapping queries and saves, and measure there what a native try costs when Python answers in the end.
- [x] C5 Compare both programs inside a cell, in the shadow and for a sample of the served replies. Give a command back when a served reply is confirmed wrong, and say the counts on the health-only port.
- [x] C6 Start the engine in the container test, with a read-only root and no capabilities. Lower its memory limit there, and see it end alone while the container serves on.

## 6. Closure

- [ ] 6.1 On the installed service, every command in `programme-public-warm` meets its row over one window, on Linux and on Windows.
  - Proof: a private report names the release and the window for each command.
- [ ] 6.2 Archive this change with `openspec archive`. Run the strict gate before and after.

## Save withdrawal (design D18)

- [ ] Record the store audit number and collection transaction heads before the first core save of an opening.
- [ ] Close the interval on withdrawal, resume its Python derivations after a restart and show completion in status.
- [ ] Run the withdrawal drill with both writers and a Python-only twin in Full CI.
- [ ] Check that the comparison sees a planted fault in each derived table.
- [ ] Derive the pages again that link to a page of the interval or name it, and take back one save of each open command in the drill.
  - Proof: the drill and `tests/test_save_rebuild.py` are red with a wrong row of such a page until the rebuild reaches it.
- [ ] Put the earlier text of a note back with `revert` in the drill, after a save by the core and a withdrawal.
- [ ] Judge what a save did against its request in the daily audit, by the exact rules of D12.
  - Proof: no difference over the conformance cases and the histories, and a difference for a lost line, a moved line, a changed word and a lost value.
- [ ] Remove outcomes and journals that are older than 30 days in the audit's daily run, also after a withdrawal.
- [ ] Hand an operation back to Python that no compared save proved, by a list beside `_OPEN` that names the operations of each command.
- [ ] Name for each operation that the core accepts the case that compares it, and turn the run red when one has none.
- [ ] Check each save by the core soon after its commit, and withdraw its command over a difference (D12). No save command is switched on before this runs.
  - Proof: `tests/test_save_check.py`: a right save leaves the switches, a wrong one turns its command off, and a save that seemed wrong during another commit does not.
- [ ] Hand the saves of every core command to Python while checks are behind, and let the core go on by itself.
  - Proof: `tests/test_save_check.py`: little memory, a failed check, a dead thread, an unreadable record and a page without its scope set each lead there, and no switch moves.
- [ ] Judge the scope set of a saved page in the check, and report damage from before a save without blame.
- [ ] Take a scope set of the core that is resolved where Python's is not, or the other way round, as a difference.
  - Proof: `tests/test_save_check_scopes.py`: a frame without its video that the core opened withdraws the command in a vault of either layout, at once and after seven days. A page that the core opened and at which Python fails withdraws it too. A frame whose video waits for its derivation, a store right after an upgrade and a policy that cannot be read withdraw nothing.
- [ ] Let a page go by name whose scope set is not made for seven days, without a withdrawal.
  - Proof: `tests/test_save_check.py`: a set that both programs leave `unresolved` is judged as right, and one that is never made holds the core for seven days and no longer.
- [ ] Take a page that Python gives no scope set as right without one at once.
  - Proof: `tests/test_save_check_scopes.py`: a file of the registries, a part of a container, a frame of such a part and a page whose front matter does not read hold nothing while the pass of the scopes cannot run.
- [ ] Say who can read a page without its scope set, without a promise that one is made, and say that the rebuild after the withdrawal makes a wrong one anew.
  - Proof: `tests/test_save_rebuild.py`: a set that opens a page to all, a lost one, one that Python cannot make and one at which Python fails are right again after the rebuild alone. `tests/test_save_check.py`: the pass of the scopes leaves a wrong set as it is, and the status says what holds for a page without one. `tests/test_save_findings.py`: the notice says it for a missing and for a wrong set.
- [ ] Withdraw the command of a save whose outcome cannot be read, and judge the earlier text that a save keeps in the history.
  - Proof: `tests/test_save_check.py`: a spoiled result withdraws the command of its journal, or all that are on without one, and a history entry with another text is a difference.
- [ ] Take a save as wrong that lacks the evidence which the core itself has to leave.
  - Proof: `tests/test_save_check_evidence.py`: a journal without the earlier text, one with another text and a second row withdraw the command, for an edit and for a replacement. A page that the store took over with a vault of files stays unjudged.
- [ ] Look for unchecked saves as far back as a token may be old, and keep over an upgrade what waits and what nobody judged.
  - Proof: `tests/test_save_check.py`: a save with an old token is checked, and three pages that wait still do after the release changed.
- [ ] Give a save up that ends every check, after at least five tries alone over at least an hour. Withdraw its command only where the check's own error ended these.
  - Proof: `tests/test_save_check.py`: such a save is found as `check_failed`, and one whose checks run out is counted as `check_ran_out` with its switch as it was. The core goes on after both, and at the third save in a row that runs out Python saves.
- [ ] Say that a save which a later one replaced before its check is not judged again there, and that the daily audit still looks at it.
  - Proof: `tests/test_save_check.py`: the save stays `changed_since` also after the later one had its check, the status says who still looks at it, and the daily audit judges both.
- [ ] Say what ends the hold after three checks in a row that ran out, and let the owner end it.
  - Proof: `tests/test_save_check.py`: the hold ends with a check that comes to its end, and at once when the owner closes the third save. `tests/test_save_findings.py`: one reply tells of it, once, and sends nobody to repair a page.
- [ ] Take an error of one rule as an error of the check at that save, and keep what the other rules found there.
  - Proof: `tests/test_save_check.py`: a `ValueError` and a `KeyError` in the rule for a text, a row, a request and a scope set lead to `check_failed` after the tries alone, with the other saves judged in the first round. A difference found before the error withdraws the command at once and counts once. A `MemoryError` stays one.
- [ ] Keep all that a damaged or older record of the checks still holds.
  - Proof: `tests/test_save_check.py`: a damaged entry is left out and counted, and a record without a later field keeps its finding and its owed withdrawal.
- [ ] Tell the person of a wrong save in the next reply, with what was asked and how to put it right.
  - Proof: `tests/test_save_findings.py`: the notice for an edited page, a new page and a row, three tellings of one finding, a name that reads like an order, a finding that only its owner closes, and one that comes after that. `tests/test_write_intake_notice.py`: the same through the notice of a signed login, also when its last check takes the names out.
- [ ] Close nothing and drop no kept text while the record of the checks cannot be read, leave no part of a copy that failed, and do not call a kept text settled whose finding may be lost.
  - Proof: `tests/test_save_findings.py`: closing a save over a damaged record changes nothing and says so, a part of a copy goes in the same call or with the closing, and the status names the lost entries first, then how to look at the text. `tests/test_save_check.py`: a save that the check could not judge is not called wrong.
- [ ] Keep the journal of a save with an open finding until its owner closes that finding.
  - Proof: `tests/test_save_findings.py`: the request and the earlier text are still printed after the daily run removed the old journals, and closing the finding drops them. The unit tests of `journal.rs`: the core's own removal leaves that journal too.
- [ ] Let the real engine save each kind on a live store, and judge it before its derived rows are made.
  - Proof: `native/test_saves_right_after.py`: no difference for a right save of each kind, and one for the same save with one other value in its request.
- [ ] Judge each edit of a note by its request, and leave an edit without a rule to Python.
  - Proof: `tests/test_save_check_edits.py`: for each edit that the core may make, right pages that the audit leaves alone, wrong ones that it finds, and an edit of a text that its caller had not read. `native/test_saves_right_after.py`: the engine's own save of the same edit.
- [ ] Count the saves for each operation in the metric, the audit, the record of the checks and the status, and give only the operation that is mostly unjudged back to Python.
  - Proof: `tests/test_save_route.py`: a source and evidence with a text and with a file, and the two edits of a plan item, have names of their own. `tests/test_save_audit.py`: two edits of one command are counted apart, and many judged saves of one do not hide the other. `tests/test_save_route.py`: an operation that the release does not accept stays in Python while the other edits go to the core.
- [ ] Add up the counts of an operation over the releases, name these releases in the status, and keep the record bounded (design D10).
  - Proof: `tests/test_save_check.py` and `tests/test_save_audit.py`: saves of two releases give one sum, each release's part stands beside it, and a release that came back counts once.
- [ ] Prove each operation with 50 saves of it on a copy of a real vault, in one run through both programs (design D10). Take an operation without a proof off `save_route._ACCEPTED` before its command is shipped `on`.
  - Proof: a private report names the release, and for each operation how many saves were equal, different and unjudged. None was different or unjudged without an explanation.
- [ ] Keep the input of a `manage_memory` save, and tell the person when it was lost, by 15 January 2027. Today the service keeps no input of a move, a removal, an export, an Entity from a connection or a schema change, whichever program saves it. When the service dies before the commit and nobody sends the call again, the save is gone and nobody is told.
  - Proof: `native/test_save_kills.py`: a save of each such operation that rolled back and is not sent again is told once, and the test's expected failure is gone.
- [ ] Lead a person from a page to the saves that replaced it.
  - Proof: `tests/test_save_findings.py`: `evermatter save-core saves PAGE` names the save of that page and no other one, also beside a journal that cannot be read.
- [ ] Run drawn, invented saves through both programs on a copy of a large vault, at least once for each operation (design D10), with a bounded time. Explain every difference before the command is switched on.
- [ ] In the same run, time one check of a save on that copy and read the memory of its process, before the first command is switched on. Until then the 60 seconds and the 1 GiB of a check are provisional.
- [ ] In the same run, time each operation in both programs, alone and beside other saves, count the saves that came back with `deadline` or `looked_before`, and read how long the other saves wait and the age of the oldest file that is not written yet. An operation with a higher median or 95th percentile than Python's, alone or beside other saves, stays with Python.
- [ ] Change the shared config file under one lock, and read the switch back.
- [ ] Show the switches, the saves of each program, the reasons, the added time and what a rebuild left out in the plain `evermatter status`.
- [ ] Say in `docs/release.md` what to do before a release without save rebuild is installed.
- [ ] Measure the rebuild for 10, 1,000 and 10,000 saves in an invented vault on the runner.
